// The Node spawn check (design m3.md 2.6): a JavaScript host starts the server with pipes, sends
// server/discover and tools/list, and reads both answers; then stdin closes and the exit code is 0.
// Run by tests/mcp/test_stdio.py with `node`; the command and arguments come from argv.
import { spawn } from "node:child_process";

const [command, ...args] = process.argv.slice(2);
const envelope = {
  "io.modelcontextprotocol/protocolVersion": "2026-07-28",
  "io.modelcontextprotocol/clientInfo": { name: "node-check", version: "1" },
  "io.modelcontextprotocol/clientCapabilities": {},
};
const child = spawn(command, args, { stdio: ["pipe", "pipe", "pipe"], windowsHide: true });

let buffer = "";
const answers = [];
const done = new Promise((resolve) => {
  child.stdout.on("data", (chunk) => {
    buffer += chunk.toString("utf8");
    let end;
    while ((end = buffer.indexOf("\n")) >= 0) {
      const line = buffer.slice(0, end).replace(/\r$/, "");
      buffer = buffer.slice(end + 1);
      if (line.length === 0) continue;
      answers.push(JSON.parse(line)); // a JSON parser must accept the trailing \r too
      if (answers.length === 2) resolve();
    }
  });
});
child.stderr.resume();

child.stdin.write(JSON.stringify({ jsonrpc: "2.0", id: 1, method: "server/discover", params: { _meta: envelope } }) + "\n");
child.stdin.write(JSON.stringify({ jsonrpc: "2.0", id: 2, method: "tools/list", params: { _meta: envelope } }) + "\n");

// Both answers arrive before stdin closes: the SDK drops requests still in flight at EOF.
await done;
child.stdin.end();
const code = await new Promise((resolve) => child.on("close", (exitCode) => resolve(exitCode)));
const ok = answers[0].id === 1 && answers[1].id === 2 && Array.isArray(answers[1].result.tools);
process.stdout.write(JSON.stringify({ ok, code, tools: answers[1].result.tools.length }) + "\n");
process.exit(ok && code === 0 ? 0 : 1);
