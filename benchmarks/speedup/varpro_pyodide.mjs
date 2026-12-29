// Gate V8 of docs/VARPRO_PLAN.md: fit_d under Pyodide in Node.
//
//   python benchmarks/speedup/varpro_e3.py pyodide-cases --out v8_cases.json
//   node benchmarks/speedup/varpro_pyodide.mjs v8_cases.json
//
// Pyodide, numpy, scipy and their bytecode overlays are loaded as web/scripts/smoke.mjs loads
// them. The Python sources are copied from the working tree rather than from the built archive,
// so that both interpreters run the same code.
import { readdirSync, readFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = resolve(HERE, "..", "..");
const PUBLIC = join(ROOT, "web", "public");
const casesPath = process.argv[2];
if (casesPath === undefined) {
  console.error("usage: node varpro_pyodide.mjs <cases.json>");
  process.exit(2);
}

const { loadPyodide } = await import(
  pathToFileURL(join(ROOT, "web", "node_modules", "pyodide", "pyodide.mjs")).href
);
const pyodide = await loadPyodide({ indexURL: join(PUBLIC, "pyodide") });
const site = pyodide.runPython(`
import sys
next(p for p in sys.path if p.endswith("site-packages"))
`);
const unpack = (file) =>
  pyodide.unpackArchive(new Uint8Array(readFileSync(join(PUBLIC, file))), "zip", {
    extractDir: site,
  });
await pyodide.loadPackage(["numpy"]);
unpack("pyodide-bytecode-numpy.zip");
await pyodide.loadPackage(["scipy"]);
unpack("pyodide-bytecode-scipy.zip");

function copy(from, to) {
  pyodide.FS.mkdirTree(to);
  for (const entry of readdirSync(from, { withFileTypes: true })) {
    const source = join(from, entry.name);
    if (entry.isDirectory()) {
      if (entry.name !== "__pycache__") copy(source, `${to}/${entry.name}`);
    } else if (entry.name.endsWith(".py")) {
      pyodide.FS.writeFile(`${to}/${entry.name}`, readFileSync(source));
    }
  }
}
copy(join(ROOT, "src", "autocircuit"), "/repo/src/autocircuit");
pyodide.FS.mkdirTree("/repo/benchmarks/speedup");
for (const name of ["varpro.py", "varpro_fit.py"]) {
  pyodide.FS.writeFile(`/repo/benchmarks/speedup/${name}`, readFileSync(join(HERE, name)));
}
pyodide.FS.writeFile("/repo/cases.json", readFileSync(casesPath));

const passed = pyodide.runPython(`
import json, sys, time, traceback
sys.path[:0] = ["/repo/src", "/repo/benchmarks/speedup"]
import numpy as np
import varpro_fit
from autocircuit.core.fit import fit
from autocircuit.core.spectrum import Spectrum

def spectrum_of(case):
    z = np.array(case["re"]) + 1j * np.array(case["im"])
    return Spectrum(np.array(case["f"]), z, {})

def run():
    with open("/repo/cases.json") as stream:
        payload = json.load(stream)
    cases = payload["cases"]
    functions = {"fit": fit, "fit_d": varpro_fit.fit_d}
    totals = {name: 0.0 for name in functions}
    failures = []
    for function in functions.values():  # warm-up
        function("R1-p(R2,C1)", spectrum_of(cases[0]), seed=99)
    for index, case in enumerate(cases):
        data = spectrum_of(case)
        label = case["spectrum"] + ":" + case["circuit"]
        for name in (("fit", "fit_d") if index % 2 == 0 else ("fit_d", "fit")):
            try:
                started = time.perf_counter()
                result = functions[name](case["circuit"], data, seed=0)
                seconds = time.perf_counter() - started
            except Exception:
                print(f"{label} {name}: EXCEPTION\\n{traceback.format_exc()}")
                failures.append(f"{label} {name} raised")
                continue
            totals[name] += seconds
            here = float(result.residuals @ result.residuals)
            there = case[name]["ssr"]
            same = f"{here:.3e}" == f"{there:.3e}"
            print(f"{label} {name:5s} ssr pyodide {here:.6g} desktop {there:.6g} "
                  f"{'equal' if same else 'DIFFERS'}  {seconds:.2f}s "
                  f"(desktop {case[name]['s']:.2f}s)")
            if name == "fit_d" and not same:
                failures.append(f"{label} fit_d ssr differs")
    ratio = totals["fit_d"] / totals["fit"] if totals["fit"] else float("nan")
    print(f"summed time: fit {totals['fit']:.1f}s, fit_d {totals['fit_d']:.1f}s, ratio {ratio:.2f}")
    complete = len(cases) == payload["expected"]
    if not complete:
        print(f"*** INCOMPLETE: {len(cases)} of {payload['expected']} cases ***")
    ok = not failures and ratio <= 0.5
    status = "INCOMPLETE" if not complete else ("PASS" if ok else "FAIL")
    print(f"V8: {status}  (no exception, fit_d ssr equal to 4 digits, time <= 0.50) {failures}")
    return complete and ok

run()
`);
process.exit(passed ? 0 : 1);
