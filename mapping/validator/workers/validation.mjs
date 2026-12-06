// Stub following the description in docs/03 (object/text are not in the snapshot)
export const invalid = (m) => Object.assign(new Error(m), { code: "invalid" });
export function object(v, keys) {
  if (!v || typeof v !== "object" || Array.isArray(v) || Object.getPrototypeOf(v) !== Object.prototype) throw invalid("Invalid input fields");
  for (const k of Object.keys(v)) if (!keys.includes(k)) throw invalid("Invalid input fields");
  return v;
}
export function text(v, name, max = 1000) {
  if (typeof v !== "string" || !v.trim() || v.length > max) throw invalid(`Invalid ${name}`);
  return v;
}
