// Script injected into every page to log what the person (or the explorer) does.
const INIT = `(() => {
  // Typed values are never a label: a field's value is the person's data (and a password field's value is the password).
  const isButton = el => el.tagName === 'BUTTON' || (el.tagName === 'INPUT' && /^(submit|button|reset|image)$/i.test(el.type || ''));
  const label = el => {
    if (!el) return '';
    const value = isButton(el) ? el.value : '';
    const t = (el.innerText || value || el.getAttribute('aria-label') || el.getAttribute('title') || el.name || el.id || '').trim();
    return t.replace(/\\s+/g, ' ').slice(0, 80);
  };
  const desc = el => {
    if (!el || !el.tagName) return {};
    const lbl = el.id && document.querySelector('label[for="' + el.id + '"]');
    return { tag: el.tagName.toLowerCase(), type: el.type || null, text: label(el),
             name: el.name || null, id: el.id || null, field_label: lbl ? label(lbl) : null,
             form: el.form ? (el.form.getAttribute('action') || el.form.id || null) : null };
  };
  const send = (kind, el, extra) => { try { window.__dadiLog({ kind, t: Date.now(), page: location.href, el: desc(el), ...(extra||{}) }); } catch (e) {} };
  document.addEventListener('click', e => {
    const el = e.target.closest('button,a,input,select,[role=button],[onclick],td,li') || e.target;
    send('click', el);
  }, true);
  document.addEventListener('submit', e => send('submit', e.target), true);
  document.addEventListener('change', e => {
    const el = e.target; const sensitive = el.type === 'password';
    send('change', el, { value: sensitive ? '***' : String(el.value).slice(0, 60) });
  }, true);
  window.__dadiMark = intent => send('intent', null, { intent });
})();`;
module.exports = { INIT };
