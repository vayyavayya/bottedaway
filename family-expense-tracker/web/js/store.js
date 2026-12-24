import { supabase } from './supabaseClient.js';
import { normalizeImage, imageToPdf } from './pdf.js';

// ---------- Auth ----------
export const auth = {
  session: () => supabase.auth.getSession().then((r) => r.data.session),
  onChange: (cb) => supabase.auth.onAuthStateChange((_e, session) => cb(session)),
  signUp: (email, password) => supabase.auth.signUp({ email, password }),
  signIn: (email, password) => supabase.auth.signInWithPassword({ email, password }),
  signOut: () => supabase.auth.signOut(),
  userId: async () => (await supabase.auth.getUser()).data.user?.id ?? null,
  email: async () => (await supabase.auth.getUser()).data.user?.email ?? null,
};

// ---------- Household ----------
export async function getMyHousehold() {
  const { data, error } = await supabase
    .from('household_members')
    .select('role, display_name, households(*)')
    .order('joined_at', { ascending: true })
    .limit(1)
    .maybeSingle();
  if (error) throw error;
  if (!data || !data.households) return null;
  return {
    household: data.households,
    membership: { role: data.role, display_name: data.display_name },
  };
}

export async function createHousehold(name, displayName) {
  const { data, error } = await supabase.rpc('create_household', {
    p_name: name,
    p_display_name: displayName || null,
  });
  if (error) throw error;
  return Array.isArray(data) ? data[0] : data;
}

export async function joinHousehold(code, displayName) {
  const { data, error } = await supabase.rpc('join_household', {
    p_code: code,
    p_display_name: displayName || null,
  });
  if (error) throw error;
  return Array.isArray(data) ? data[0] : data;
}

export async function getMembers(householdId) {
  const { data } = await supabase
    .from('household_members')
    .select('user_id, role, display_name')
    .eq('household_id', householdId);
  return data || [];
}

// ---------- Categories ----------
export async function getCategories(householdId) {
  const { data, error } = await supabase
    .from('categories')
    .select('*')
    .eq('household_id', householdId)
    .order('sort_order');
  if (error) throw error;
  return data || [];
}

// ---------- Upload + AI analysis ----------
export async function uploadAndAnalyze({ householdId, file, docType, onStatus }) {
  const isPdf = file.type === 'application/pdf' || /\.pdf$/i.test(file.name || '');
  const isImage = !isPdf;

  onStatus?.('Saving document…');
  const userId = await auth.userId();
  const { data: doc, error } = await supabase
    .from('documents')
    .insert({
      household_id: householdId,
      uploaded_by: userId,
      doc_type: docType,
      original_filename: file.name || null,
      mime_type: isPdf ? 'application/pdf' : 'image/jpeg',
      status: 'uploaded',
    })
    .select()
    .single();
  if (error) throw error;

  const base = `${householdId}/${doc.id}`;
  let storagePath;
  let pdfPath = null;

  if (isImage) {
    onStatus?.('Preparing photo…');
    const { jpegBlob, dataUrl, width, height } = await normalizeImage(file);
    storagePath = `${base}/original.jpg`;
    const up1 = await supabase.storage.from('documents')
      .upload(storagePath, jpegBlob, { contentType: 'image/jpeg', upsert: true });
    if (up1.error) throw up1.error;

    // Store a PDF copy of the bill, as requested.
    const pdfBlob = imageToPdf(dataUrl, width, height);
    pdfPath = `${base}/document.pdf`;
    await supabase.storage.from('documents')
      .upload(pdfPath, pdfBlob, { contentType: 'application/pdf', upsert: true });
  } else {
    const ext = (file.name?.split('.').pop() || 'pdf').toLowerCase();
    storagePath = `${base}/original.${ext}`;
    const up = await supabase.storage.from('documents')
      .upload(storagePath, file, { contentType: 'application/pdf', upsert: true });
    if (up.error) throw up.error;
    pdfPath = storagePath;
  }

  await supabase.from('documents')
    .update({ storage_path: storagePath, pdf_path: pdfPath })
    .eq('id', doc.id);

  onStatus?.('Reading with AI…');
  const { data: result, error: fnErr } = await supabase.functions.invoke('analyze-document', {
    body: { document_id: doc.id },
  });
  if (fnErr) {
    let msg = fnErr.message || 'Analysis failed';
    try {
      const body = await fnErr.context?.json?.();
      if (body?.error) msg = body.error;
    } catch { /* ignore */ }
    throw new Error(msg);
  }
  if (result?.error) throw new Error(result.error);
  return { document: doc, result };
}

// ---------- Documents ----------
export async function listDocuments(householdId) {
  const { data, error } = await supabase
    .from('documents')
    .select('*, receipts(merchant, total, currency, purchased_at)')
    .eq('household_id', householdId)
    .order('created_at', { ascending: false });
  if (error) throw error;
  return data || [];
}

export async function getDocumentDetail(docId) {
  const [{ data: doc }, { data: receipts }, { data: txns }] = await Promise.all([
    supabase.from('documents').select('*').eq('id', docId).single(),
    supabase.from('receipts')
      .select('*, categories(name, icon, color), line_items(*)')
      .eq('document_id', docId),
    supabase.from('transactions')
      .select('*, categories(name, icon, color)')
      .eq('document_id', docId)
      .order('txn_date', { ascending: true }),
  ]);
  return { doc, receipt: receipts?.[0] || null, transactions: txns || [] };
}

export async function deleteDocument(doc) {
  // Remove ledger rows that wouldn't cascade (bank-statement lines have no receipt).
  await supabase.from('transactions').delete().eq('document_id', doc.id);
  const paths = [doc.storage_path, doc.pdf_path].filter(Boolean)
    .filter((v, i, a) => a.indexOf(v) === i);
  if (paths.length) await supabase.storage.from('documents').remove(paths);
  const { error } = await supabase.from('documents').delete().eq('id', doc.id);
  if (error) throw error;
}

export async function signedUrl(path) {
  if (!path) return null;
  const { data } = await supabase.storage.from('documents').createSignedUrl(path, 3600);
  return data?.signedUrl || null;
}

// ---------- Transactions / insights ----------
export async function getTransactions(householdId, fromDate, toDate) {
  const { data, error } = await supabase
    .from('transactions')
    .select('id, txn_date, merchant, description, amount, direction, currency, category_id, source, categories(name, icon, color)')
    .eq('household_id', householdId)
    .eq('excluded', false)          // self-transfers between own accounts stay hidden
    .gte('txn_date', fromDate)
    .lte('txn_date', toDate)
    .order('txn_date', { ascending: false });
  if (error) throw error;
  return data || [];
}

// Same rows as getTransactions over a longer span, paged past PostgREST's
// 1000-row cap so months of bank feed history come back complete.
export async function getTransactionsSpan(householdId, fromDate, toDate) {
  const PAGE = 1000;
  const all = [];
  for (let from = 0; ; from += PAGE) {
    const { data, error } = await supabase
      .from('transactions')
      .select('id, txn_date, merchant, description, amount, direction, currency, category_id, source, categories(name, icon, color)')
      .eq('household_id', householdId)
      .eq('excluded', false)
      .gte('txn_date', fromDate)
      .lte('txn_date', toDate)
      .order('txn_date', { ascending: false })
      .order('id', { ascending: true })
      .range(from, from + PAGE - 1);
    if (error) throw error;
    all.push(...(data || []));
    if (!data || data.length < PAGE) return all;
  }
}

export async function updateTransactionCategory(txnId, categoryId) {
  const { error } = await supabase.from('transactions')
    .update({ category_id: categoryId }).eq('id', txnId);
  if (error) throw error;
}

// ---------- Feedback / "Improve Hearth" box ----------
const FEEDBACK_FIELDS = 'id, user_id, author_name, kind, message, status, resolution_note, created_at, updated_at';

// Returns the inserted row so the box can show it immediately.
// ---------- Loans ----------
export async function getLoans(householdId) {
  const { data, error } = await supabase
    .from('loans').select('*').eq('household_id', householdId).order('balance', { ascending: false });
  if (error) throw error;
  return data || [];
}

export async function saveLoan(householdId, loan) {
  const row = { ...loan, household_id: householdId };
  delete row.id;
  const q = loan.id
    ? supabase.from('loans').update(row).eq('id', loan.id)
    : supabase.from('loans').insert({ ...row, created_by: await auth.userId() });
  const { error } = await q;
  if (error) throw error;
}

export async function deleteLoan(id) {
  const { error } = await supabase.from('loans').delete().eq('id', id);
  if (error) throw error;
}

export async function updateSavingsTarget(householdId, pct) {
  const { error } = await supabase.from('households')
    .update({ savings_target_pct: pct }).eq('id', householdId);
  if (error) throw error;
}

// ---------- Purchase reviews ----------
export async function getPurchaseReviews(householdId) {
  const { data, error } = await supabase
    .from('purchase_reviews')
    .select('transaction_id, status, what, why, verdict, headline, feedback, tip, updated_at')
    .eq('household_id', householdId)
    .order('updated_at', { ascending: false })
    .limit(200);
  if (error) throw error;
  return data || [];
}

export async function dismissPurchase(householdId, transactionId) {
  const { error } = await supabase.from('purchase_reviews').insert({
    household_id: householdId,
    transaction_id: transactionId,
    user_id: await auth.userId(),
    status: 'dismissed',
  });
  if (error) throw error;
}

export async function reviewPurchase(transactionId, what, why) {
  const { data, error } = await supabase.functions.invoke('purchase-review', {
    body: { transaction_id: transactionId, what, why },
  });
  if (error) {
    let msg = error.message || 'Review unavailable';
    try {
      const body = await error.context?.json?.();
      if (body?.error) msg = body.error;
    } catch { /* ignore */ }
    throw new Error(msg);
  }
  if (data?.error) throw new Error(data.error);
  return data.review;
}

// ---------- Feedback ----------
export async function sendFeedback({ householdId, authorName, kind, message, context }) {
  const userId = await auth.userId();
  const { data, error } = await supabase.from('feedback').insert({
    household_id: householdId,
    user_id: userId,
    author_name: authorName || null,
    kind,
    message,
    context,
  }).select(FEEDBACK_FIELDS).single();
  if (error) throw error;
  return data;
}

// Newest first.
export async function listFeedback(householdId, limit = 50) {
  const { data, error } = await supabase
    .from('feedback')
    .select(FEEDBACK_FIELDS)
    .eq('household_id', householdId)
    .order('created_at', { ascending: false })
    .limit(limit);
  if (error) throw error;
  return data || [];
}

// Heartbeat of the live worker on the Mac ({ last_seen, detail }), or null when it has
// never run or the table isn't deployed yet.
export async function getHeartbeat(name) {
  const { data, error } = await supabase
    .from('service_heartbeats')
    .select('last_seen, detail')
    .eq('name', name)
    .maybeSingle();
  if (error) return null;
  return data;
}

// ---------- Assistant ----------
export async function askAssistant(question, history) {
  // Make sure the auth token is fresh before invoking (stale tokens after long
  // background periods otherwise cause a one-off 401).
  try { await supabase.auth.getSession(); } catch { /* ignore */ }

  let lastErr;
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      const { data, error } = await supabase.functions.invoke('ask', {
        body: { question, history },
      });
      if (error) {
        let msg = error.message || 'Assistant unavailable';
        try {
          const body = await error.context?.json?.();
          if (body?.error) msg = body.error;
        } catch { /* ignore */ }
        throw new Error(msg);
      }
      if (data?.error) throw new Error(data.error);
      return data.answer;
    } catch (e) {
      lastErr = e;
      const network = /failed to (send|fetch)|networkerror|load failed/i.test(String(e?.message));
      if (network && attempt === 0) {
        await new Promise((r) => setTimeout(r, 1500));  // brief retry on flaky networks
        continue;
      }
      if (network) throw new Error('Can’t reach the server — check your internet connection and try again.');
      throw e;
    }
  }
  throw lastErr;
}
