/* Execute the inline script from the original Homework 6 file without rewriting its rules. */
const fs = require("node:fs");
const vm = require("node:vm");
const crypto = require("node:crypto");
const [source, input] = process.argv.slice(2);
if (!source || !input) throw Error("Usage: node evaluation/homework6.cjs original.html --samples|deck.txt");
const original = fs.readFileSync(source);
const html = original.toString("utf8");
const scripts = Array.from(html.matchAll(/<script>([\s\S]*?)<\/script>/gi));
if (scripts.length !== 1) throw Error("Expected the original single inline script.");
const elements = new Map();
function element(id) {
  if (!elements.has(id)) elements.set(id, {});
  return elements.get(id);
}
const weights = {};
for (const match of html.matchAll(/<input\b[^>]*\bid="w-(\w+)"[^>]*\bvalue="([^"]+)"[^>]*>/g)) {
  element("w-" + match[1]).value = match[2];
  weights[match[1]] = Number(match[2]);
}
if (Object.keys(weights).length !== 5) throw Error("Expected five original weight inputs.");
const document = {getElementById: element, querySelectorAll: () => []};
const context = vm.createContext({ document });
vm.runInContext(scripts[0][1], context, {timeout: 2000});
function screen(text) {
  element("deck").value = text;
  vm.runInContext("screen()", context, {timeout: 2000});
  const criteria = vm.runInContext("Object.fromEntries(Object.keys(RULES).map(k => [k, RULES[k]($('deck').value)]))",
                                  context, {timeout: 2000});
  return {total: Number(element("score").innerHTML.split("<")[0]), verdict: element("pill").textContent,
          criteria, memo: element("memo").textContent};
}
const results = input === "--samples" ? {
  s1: screen(vm.runInContext("SAMPLES.s1", context)),
  s2: screen(vm.runInContext("SAMPLES.s2", context)),
} : {deck: screen(fs.readFileSync(input, "utf8"))};
console.log(JSON.stringify({source_sha256: crypto.createHash("sha256").update(original).digest("hex"),
                            weights, results}, null, 2));
