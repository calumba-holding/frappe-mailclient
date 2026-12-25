import { availableParallelism } from "node:os";
import { fileURLToPath } from "node:url";
import tear from "@anomaly/tear/package.json" with { type: "json" };

const args = process.argv.slice(2);
const has = (flag) => args.some((arg) => arg === flag || arg.startsWith(`${flag}=`));
if (!has("--runs")) args.unshift("--runs", "200");
if (!has("--jobs")) args.unshift("--jobs", String(Math.min(4, availableParallelism())));

const cli = new URL(tear.bin.tear, import.meta.resolve("@anomaly/tear/package.json"));
process.argv = [process.execPath, fileURLToPath(cli), "test", ...args];
await import(cli);
