/**
 * 从运行中的 FastAPI (/openapi.json) 生成 TypeScript API 类型声明。
 * 用法：先启动 scripts/run_dashboard.py，再执行 `npm run gen:api`。
 */
import { execSync } from "node:child_process";
import { resolve, dirname } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const target = process.env.QE_API_TARGET ?? "http://127.0.0.1:8000";
const out = resolve(root, "src/lib/api-types.gen.ts");

execSync(`npx openapi-typescript "${target}/openapi.json" -o "${out}"`, {
  cwd: root,
  stdio: "inherit",
});
console.log(`[gen:api] 已生成 ${out}`);
