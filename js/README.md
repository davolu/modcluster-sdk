# modcluster (JavaScript / TypeScript)

Run tiny CPU-only ModCluster specialist AI models locally in **Node.js** and the **browser**. Zero GPU required, and in the browser your users' data never leaves the tab.

```bash
npm install modcluster onnxruntime-node   # Node.js
npm install modcluster onnxruntime-web    # Browser
```

```ts
import { ModCluster } from "modcluster";          // Node.js
// import { ModCluster } from "modcluster/web";   // Browser: onnxruntime-web WASM SIMD + IndexedDB weight cache

const mc = new ModCluster({ maxMemoryMB: 128 });
console.log(mc.info("privacy/pii-detector"));     // architecture, size_mb, input_format, example_input, example_output

const out = await mc.run("privacy/pii-detector", "My SSN is 123-45-6789");
const both = await mc.runMany(["privacy/pii-detector", "privacy/pii-redactor"], draft);
const guard = mc.pipeline(["privacy/pii-detector", "privacy/pii-redactor"], {
  stopIf: (step, out) => step === "privacy/pii-detector" && out.entities.length === 0,
});
await guard.run(draft);
```

- Dual ESM and CommonJS builds with TypeScript types (`require("modcluster")` works).
- `onnxruntime-node` and `onnxruntime-web` are optional peer dependencies: install the one you need.
- Weights that are not published yet: `new ModCluster({ localPaths: { "privacy/pii-detector": "/path/model.onnx" } })` (a URL in the browser).
- 4-bit `cr4`, NumPy and LightGBM models: run `modcluster serve` (Python package) and call it with `new ModClusterHttp("http://127.0.0.1:8080")`.
- Browser multi-threading needs `COOP`/`COEP` headers on your site; otherwise models run single-threaded WASM SIMD.

Full docs and the model catalog: https://github.com/davolu/modcluster-sdk and https://modcluster.com

SDK code: Apache License 2.0. Model weights: ModCluster Community License.
