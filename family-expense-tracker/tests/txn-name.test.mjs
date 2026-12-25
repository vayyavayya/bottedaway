// node tests/txn-name.test.mjs — display name of payment-processor transactions.
import assert from 'node:assert/strict';
import { txnName } from '../web/js/ui.js';

const pp = 'PayPal Europe S.a.r.l. et Cie S.C.A';
assert.equal(txnName({ merchant: pp, description: '1234/PP.1.PP/. Rail Co GmbH, Ihr Einkauf bei Rail Co GmbH PayPal Europe S.a.r.l.' }), 'Rail Co GmbH (PayPal)');
assert.equal(txnName({ merchant: pp, description: '1234/PP.1.PP/. Shop AG, Ihr Einkauf bei Shop AG\n1234' }), 'Shop AG (PayPal)');
assert.equal(txnName({ merchant: pp, description: '1234/. , Ihr Einkauf bei' }), pp);
assert.equal(txnName({ merchant: pp, description: '1234/PP.1.PP/. , Ihr Einkauf bei PayPal Europe S.a.r.l. et Cie S.C.A\n1234' }), pp);
assert.equal(txnName({ merchant: 'PAYPAL *SOME SHOP', description: 'PAYPAL *SOME SHOP' }), 'SOME SHOP (PayPal)');
assert.equal(txnName({ merchant: 'PAYPAL', description: 'INSTANT TRANSFER' }), 'PAYPAL');
assert.equal(txnName({ merchant: null, description: 'Fee due to SEPA Direct Debit of 1.00 from PayPal Europe' }), 'Fee due to SEPA Direct Debit of 1.00 from PayPal Europe');
assert.equal(txnName({ merchant: 'Rewe', description: 'x' }), 'Rewe');
assert.equal(txnName({}), 'Transaction');
assert.equal(txnName({}, 'Purchase'), 'Purchase');
console.log('txn-name: ok');
