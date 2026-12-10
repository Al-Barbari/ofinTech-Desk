// First-launch chooser window. Uses only the deskSetup bridge from the preload script.
// All user-visible strings are kept in STRINGS so the shell can be translated in one place.
const STRINGS = {
  title: "OfinTech Desk — Choose how to start",
  heading: "How do you want to use OfinTech Desk?",
  lead: "Choose where your workspaces live. You can switch later from File → Connect to a Team Server….",
  localTitle: "Work on this computer",
  localDesc: "Keep files, ledgers and settings on this machine for one person, with no account required.",
  localButton: "Work on this computer",
  localStarting: "Starting…",
  remoteTitle: "Sign in to a Team Server",
  remoteDesc: "Connect to your organisation's OfinTech Desk server to share workspaces, approvals and dashboards.",
  urlLabel: "Server address",
  urlPlaceholder: "https://desk.yourcompany.com",
  connectButton: "Connect",
  checking: "Checking…",
  hint: "Tip: you can change this choice at any time from the File menu.",
};

document.title = STRINGS.title;
document.getElementById("heading").textContent = STRINGS.heading;
document.getElementById("lead").textContent = STRINGS.lead;
document.getElementById("local-title").textContent = STRINGS.localTitle;
document.getElementById("local-desc").textContent = STRINGS.localDesc;
document.getElementById("local").textContent = STRINGS.localButton;
document.getElementById("remote-title").textContent = STRINGS.remoteTitle;
document.getElementById("remote-desc").textContent = STRINGS.remoteDesc;
document.getElementById("url-label").textContent = STRINGS.urlLabel;
document.getElementById("url").placeholder = STRINGS.urlPlaceholder;
document.getElementById("connect").textContent = STRINGS.connectButton;
document.getElementById("hint").textContent = STRINGS.hint;

const localBtn = document.getElementById("local");
const connectBtn = document.getElementById("connect");
const form = document.getElementById("form");
const input = document.getElementById("url");
const error = document.getElementById("error");

let busy = false;
function setBusy(next) {
  busy = next;
  localBtn.disabled = next;
  connectBtn.disabled = next;
  input.disabled = next;
}

localBtn.focus();

localBtn.addEventListener("click", async () => {
  if (busy) return;
  setBusy(true);
  error.textContent = "";
  localBtn.textContent = STRINGS.localStarting;
  const r = await window.deskSetup.setServer(null);
  if (!r.ok) {
    error.textContent = r.error;
    localBtn.textContent = STRINGS.localButton;
    setBusy(false);
  }
});

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  if (busy) return;
  setBusy(true);
  error.textContent = STRINGS.checking;
  const r = await window.deskSetup.setServer(input.value.trim());
  if (!r.ok) {
    error.textContent = r.error;
    setBusy(false);
    input.focus();
  }
});
