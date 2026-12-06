// Flow for examples/portal_legacy.py (a JSON API behind a single page): log in, search a product, create and cancel an order.
// DADI_USER=demo DADI_PASS=demo node capture.js http://127.0.0.1:8765/ cap_spa --headless --script=examples/flows/legacy_spa.js
module.exports = async (page, mark) => {
  await page.waitForTimeout(800);
  mark('log in');
  await page.fill('#u', process.env.DADI_USER || 'demo'); await page.fill('#p', process.env.DADI_PASS || 'demo');
  await page.click('#loginbtn'); await page.waitForTimeout(800);
  mark('search product');
  await page.fill('#q', 'pallet'); await page.click('#search'); await page.waitForTimeout(800);
  mark('create order');
  await page.click('#create'); await page.waitForTimeout(800);
  mark('cancel order');
  await page.click('#cancel'); await page.waitForTimeout(800);
};
