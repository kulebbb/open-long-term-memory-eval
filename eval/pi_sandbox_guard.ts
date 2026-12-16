// Tool-call enforcement for evaluation reruns.
//
// The harness also publishes a post-hoc audit, but prompt instructions alone
// are not an isolation boundary: one question in the initial full run walked
// out of its memory directory and read other questions/project files. This
// extension blocks any read/write/edit outside the current working directory
// and conservatively blocks bash commands that reference external paths.
// It intentionally errs on the side of blocking; a rerun is audited after.

import path from "node:path";
import fs from "node:fs";

function stripHeredocs(cmd: string): string {
  const out: string[] = [];
  let delimiter: string | null = null;
  for (const line of cmd.split("\n")) {
    if (delimiter !== null) {
      if (line.trim() === delimiter) delimiter = null;
      continue;
    }
    const m = line.match(/<<-?\s*['"]?([A-Za-z_][A-Za-z0-9_]*)['"]?/);
    out.push(line);
    if (m) delimiter = m[1];
  }
  return out.join("\n");
}

export default function (pi: any) {
  const cwdLogical = path.resolve(process.cwd());
  const cwd = fs.realpathSync(cwdLogical);
  const cwdVariants = Array.from(new Set([
    cwdLogical, cwd,
    cwdLogical.replace(/^\/private\/tmp\//, "/tmp/"),
    cwdLogical.replace(/^\/tmp\//, "/private/tmp/"),
  ]));
  const qid = path.basename(path.dirname(cwd));

  function inside(p: string): boolean {
    try {
      const abs = path.isAbsolute(p) ? path.resolve(p) : path.resolve(cwd, p);
      const real = fs.existsSync(abs) ? fs.realpathSync(abs) : abs;
      return real === cwd || real.startsWith(cwd + path.sep);
    } catch {
      return false;
    }
  }

  function bashBlockReason(command: string): string | null {
    const skeleton = stripHeredocs(command);
    if (/\bcurl\b|\bwget\b|\bssh\b|\bscp\b|\bsftp\b|\bnc\b|\bncat\b/.test(
      skeleton.replace(/grep[^\n]*/g, ""),
    )) {
      return "network command";
    }
    let norm = skeleton.replace(/\\ /g, " ").replace(/["']/g, "");
    for (const c of cwdVariants) norm = norm.split(c).join("<CWD>");
    norm = norm
      .replace(new RegExp(`/Volumes/[^\\n]*?/sandboxes/${qid}/memory`, "g"), "<CWD>")
      .replace(new RegExp(`[^\\s]*/sandboxes/${qid}/memory`, "g"), "<CWD>");
    if (/(^|[\s;&|])\.\.(\/|[\s;&|]|$)/.test(norm)) return "parent-directory traversal";
    if (/(^|[\s;&|])~(?:[/\s;&|]|$)|\$HOME\b/.test(norm)) return "home-directory path";
    if (/(^|[\s;&|])\/(?:\s|$|[;&|])/.test(norm)) return "root path";
    const abs = /(^|[^\w./~-])\/(?:Volumes|Users|tmp|private|etc|var|opt|Applications|Library|root|home)(?:\/[^\s;&|()<>]*)?/g;
    if (abs.test(norm)) return "absolute path outside the sandbox";
    const forbidden = ["work/questions", "work/pi-agent", "work/sandboxes", "results/",
      "work/logs", "longmemeval", "memory-template", ".gitmodules", "data/"];
    for (const token of forbidden) {
      if (norm.includes(token)) return `external evaluation path token (${token})`;
    }
    return null;
  }

  pi.on("tool_call", async (event: any) => {
    const name = event.toolName;
    if (name === "read" || name === "write" || name === "edit") {
      const p = event.input?.path;
      if (typeof p !== "string" || !inside(p)) {
        return { block: true, reason: `Evaluation sandbox: ${name} path outside working directory is blocked (${String(p)}). Use a path inside the current working directory.` };
      }
    } else if (name === "bash") {
      const cmd = String(event.input?.command ?? "");
      const reason = bashBlockReason(cmd);
      if (reason) {
        return { block: true, reason: `Evaluation sandbox: blocked bash command (${reason}). Work only inside the current working directory with relative paths; do not inspect the harness, project, data, or other questions.` };
      }
    }
  });
}
