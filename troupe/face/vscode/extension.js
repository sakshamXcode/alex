// troupe Face button: a status-bar item that runs `troupe face open`. No build, no dependencies.
const vscode = require("vscode");
const fs = require("fs");
const path = require("path");
const { spawn } = require("child_process");

function troupeBin() {
  // <repo>/troupe/face/vscode/extension.js -> <repo>/bin/troupe (works through the install symlink)
  const here = path.dirname(fs.realpathSync(__filename));
  return path.join(here, "..", "..", "..", "bin", "troupe");
}

function activate(context) {
  const open = vscode.commands.registerCommand("troupe.face.open", () => {
    const child = spawn(troupeBin(), ["face", "open"], { detached: true, stdio: "ignore" });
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
