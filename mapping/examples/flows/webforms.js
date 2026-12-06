// An operator's workday on the SGT portal (WebForms), done once, as a person or the CUA agent would.
// It is "what the person does", not mapping code: the mapper knows nothing about this site.
// node capture.js http://127.0.0.1:8771/SGT/Login.aspx cap_wf --headless --script=examples/flows/webforms.js --repeat=2
// Two passes with different inputs, so the mapper can tell parameters from constants.
const DATA = [
  { status: 'Emitida', rut: '76.111.222-3', region: '13', comuna: 'Providencia', packages: '4', weight: '80.5', desc: 'Cajas de cerámica', newStatus: 'En tránsito', reason: 'RUT del destinatario mal ingresado' },
  { status: 'En tránsito', rut: '78.555.666-7', region: '08', comuna: 'Concepción', packages: '12', weight: '310', desc: 'Sacos de fertilizante', newStatus: 'Entregada', reason: 'Cliente canceló el despacho' },
];
const C = n => `[name="ctl00$cph$${n}"]`;

module.exports = async (page, mark, { run }) => {
  const d = DATA[run % DATA.length];
  const settle = () => page.waitForLoadState('networkidle').catch(() => {});
  if (await page.locator(C('txtClave')).count()) {
    mark('log in');
    await page.fill(C('txtUsuario'), process.env.DADI_USER || 'operador');
    await page.fill(C('txtClave'), process.env.DADI_PASS || 'sgt2026');
    await Promise.all([page.waitForNavigation(), page.click(C('btnIngresar'))]);
  }
  await page.waitForTimeout(2600);  // notification polling runs while the person looks at the page

  mark('search guide');
  await page.click('text=Buscar guías'); await settle();
  await page.selectOption(C('ddlEstado'), d.status);
  await Promise.all([page.waitForNavigation(), page.click(C('btnBuscar'))]);

  mark('view guide detail');
  await Promise.all([page.waitForNavigation(), page.click('#ctl00_cph_gvGuias tr:nth-child(2) a')]);
  await page.waitForTimeout(400);

  mark('create dispatch guide');
  await page.click('text=Nueva guía'); await settle();
  await page.fill(C('txtRutCliente'), d.rut);
  await page.press(C('txtRutCliente'), 'Tab');            // triggers the customer lookup by RUT (.asmx)
  await page.waitForTimeout(500);
  await Promise.all([page.waitForNavigation(), page.selectOption(C('ddlRegion'), d.region)]);  // dropdown postback
  await page.selectOption(C('ddlComuna'), d.comuna);
  await page.fill(C('txtBultos'), d.packages);
  await page.fill(C('txtPeso'), d.weight);
  await page.fill(C('txtDescripcion'), d.desc);
  await Promise.all([page.waitForNavigation(), page.click(C('btnGuardar'))]);
  await page.waitForTimeout(300);

  mark('change guide status');
  await page.selectOption(C('ddlNuevoEstado'), d.newStatus);
  await Promise.all([page.waitForNavigation(), page.click(C('btnCambiarEstado'))]);

  mark('print guide');
  const href = await page.getAttribute('#ctl00_cph_lnkImprimir', 'href');
  await page.evaluate(h => fetch(h).then(r => r.blob()), href);  // opens the PDF
  await page.waitForTimeout(300);

  mark('void guide');
  await Promise.all([page.waitForNavigation(), page.click('#ctl00_cph_lnkAnular')]);   // opens the panel (postback)
  await page.fill(C('txtMotivo'), d.reason);
  await Promise.all([page.waitForNavigation(), page.click(C('btnConfirmarAnulacion'))]);

  mark('export guides report');
  await page.click('text=Buscar guías'); await settle();
  await Promise.all([page.waitForEvent('download').catch(() => null), page.click(C('btnExportar'))]);
  await page.waitForTimeout(500);
};
