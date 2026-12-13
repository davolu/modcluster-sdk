// node examples/node/redact.mjs /path/to/privacy-pii-secret-detector.int8.onnx
import { ModCluster } from "modcluster";

const mc = new ModCluster({ localPaths: { "privacy/pii-detector": process.argv[2] } });
const { entities, redacted_text } = await mc.run("privacy/pii-detector", "Hi, I am John Smith. My SSN is 123-45-6789, call 415-555-0192.");
console.log(entities);
console.log(redacted_text);
