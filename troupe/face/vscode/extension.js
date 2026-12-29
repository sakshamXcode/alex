// troupe Face button: a status-bar item that runs `troupe face open`. No build, no dependencies.
const vscode = require("vscode");
const fs = require("fs");
const path = require("path");
const { spawn } = require("child_process");

function troupeBin() {
  // <repo>/troupe/face/vscode/extension.js -> <repo>/bin/troupe (works through the install symlink)
  // A copy (Windows without symlinks) carries root.txt instead, written by `troupe install --face`.
  const here = path.dirname(fs.realpathSync(__filename));
  const note = path.join(here, "root.txt");
  const root = fs.existsSync(note) ? fs.readFileSync(note, "utf8").trim() : path.join(here, "..", "..", "..");
  return path.join(root, "bin", "troupe");
}

function activate(context) {
  const open = vscode.commands.registerCommand("troupe.face.open", () => {
    const windows = process.platform === "win32";
    const child = windows
      ? spawn(process.env.ComSpec || "cmd.exe", ["/d", "/c", troupeBin() + ".cmd", "face", "open"], { stdio: "ignore", windowsHide: true })
      : spawn(troupeBin(), ["face", "open"], { detached: true, stdio: "ignore" });
    child.on("error", (err) => vscode.window.showErrorMessage("troupe face: " + err.message));
    child.unref();
  });
  const item = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 10000);
  item.text = "$(sparkle) Face";
  item.tooltip = "Open troupe Face";
  item.command = "troupe.face.open";
  item.show();
  context.subscriptions.push(open, item);
}

function deactivate() {}

module.exports = { activate, deactivate };
