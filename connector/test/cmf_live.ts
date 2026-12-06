import { loadCatalog } from "../src/catalog.js";
import { execute } from "../src/executor.js";
const [site] = loadCatalog(new URL("../catalog/cmf_chile", import.meta.url).pathname);
// Llama las tools de CMF Chile directo contra el sitio en vivo: npm run test:cmf -- '[["tool",{args}]]'
const calls: [string, any][] = JSON.parse(process.argv[2] || '[["hechos_esenciales_recientes",{}]]');
for (const [n, a] of calls) {
  const t = site.tools.find((x) => x.name === n)!;
  const r: any = await execute("u", site, t, a);
  const p = r.pasos[0];
  console.log("==", n, p.status, p.omitido || "", "tablas", (p.tablas || []).map((x: any) => x.length));
  for (const x of (p.tablas || []).slice(0, 4)) console.log("   ", JSON.stringify(x.slice(0, 3)).slice(0, 400));
  if (p.texto && !p.tablas) console.log("   ", p.texto.slice(0, 300));
}
