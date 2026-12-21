(() => {
  "use strict";
  const variants = {
    minimal: {name: "Minimal", theme: "dark"},
    trace: {name: "Trace", theme: "dark"},
    workspace: {name: "Workspace", theme: "dark"},
    compact: {name: "Compact", theme: "dark"},
    bench: {name: "Bench light", theme: "light"}
  };
  const params = new URLSearchParams(location.search);
  const selected = variants[params.get("variant")] ? params.get("variant") : "minimal";
  document.documentElement.dataset.theme = variants[selected].theme;
  document.body.classList.add("variant-" + selected);
  const picker = document.getElementById("variant-select");
  picker.value = selected;
  picker.addEventListener("change", () => {
    const next = new URL(location.href);
    next.searchParams.set("variant", picker.value);
    location.assign(next.toString());
  });

  // Keep the mock conversation honest: this is a real interactive page, not a connected model session.
  const readableLabels = document.createElement("link");
  readableLabels.rel = "stylesheet";
  readableLabels.href = "./tweaks.css";
  document.head.append(readableLabels);
  document.querySelectorAll(".message-model").forEach(label => { label.textContent = "Preview"; });
  document.querySelector(".model-select").textContent = "Demo model";
  const modelCard = document.querySelector(".model-card");
  if (modelCard) {
    modelCard.querySelector("strong").textContent = "Demo model";
    modelCard.querySelector("small").textContent = "Not connected";
  }
  document.querySelector(".composer-footnote span:first-child").textContent = "Interactive prototype · no model connected";

  const toast = document.getElementById("toast");
  let toastTimer;
  function showToast(message) {
    toast.textContent = message;
    toast.classList.add("visible");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toast.classList.remove("visible"), 1800);
  }

  document.querySelectorAll("[data-nav]").forEach(button => {
    button.addEventListener("click", () => {
      document.querySelectorAll("[data-nav]").forEach(item => item.classList.toggle("active", item === button));
      showToast(button.dataset.nav + " preview");
    });
  });
  document.getElementById("new-chat").addEventListener("click", () => {
    document.getElementById("conversation").innerHTML = '<div class="date-divider"><span>New conversation</span></div><article class="message assistant-message"><div class="assistant-avatar">K</div><div class="assistant-body"><div class="assistant-heading"><strong>Kova</strong><span class="message-model">Preview</span></div><div class="message-content"><p>What would you like to work on?</p></div></div></article>';
    document.getElementById("chat-title").textContent = "New chat";
    document.getElementById("prompt").focus();
  });
  document.getElementById("composer").addEventListener("submit", event => {
    event.preventDefault();
    const prompt = document.getElementById("prompt");
    const value = prompt.value.trim();
    if (!value) return;
    const user = document.createElement("article");
    user.className = "message user-message";
    const content = document.createElement("div");
    content.className = "message-content";
    const paragraph = document.createElement("p");
    paragraph.textContent = value;
    content.append(paragraph);
    const avatar = document.createElement("div");
    avatar.className = "user-avatar";
    avatar.textContent = "W";
    user.append(content, avatar);
    document.getElementById("conversation").append(user);
    prompt.value = "";
    const reply = document.createElement("article");
    reply.className = "message assistant-message";
    const mark = document.createElement("div");
    mark.className = "assistant-avatar";
    mark.textContent = "K";
    const body = document.createElement("div");
    body.className = "assistant-body";
    const heading = document.createElement("div");
    heading.className = "assistant-heading";
    const name = document.createElement("strong");
    name.textContent = "Kova";
    const label = document.createElement("span");
    label.className = "message-model";
    label.textContent = "Preview";
    heading.append(name, label);
    const answer = document.createElement("div");
    answer.className = "message-content";
    const text = document.createElement("p");
    text.textContent = "This is an interactive interface preview. The selected design is " + variants[selected].name + ". The real chat backend is not connected in this showcase.";
    answer.append(text);
    body.append(heading, answer);
    reply.append(mark, body);
    document.getElementById("conversation").append(reply);
    reply.scrollIntoView({behavior: "smooth", block: "nearest"});
  });
  document.querySelectorAll(".mode-button").forEach(button => {
    button.addEventListener("click", () => {
      document.querySelectorAll(".mode-button").forEach(item => item.classList.toggle("active", item === button));
      showToast(button.textContent + " mode preview");
    });
  });
  document.querySelector(".share-button").addEventListener("click", () => showToast("Share is not connected in this preview"));
  document.querySelector(".more-button").addEventListener("click", () => showToast("More options preview"));
  document.querySelector(".sidebar-collapse").addEventListener("click", () => {
    document.querySelector(".app-shell").classList.toggle("sidebar-collapsed");
    const shell = document.querySelector(".app-shell");
    shell.style.gridTemplateColumns = shell.classList.contains("sidebar-collapsed") ? "0 minmax(0, 1fr)" : "";
    document.querySelector(".sidebar").style.display = shell.classList.contains("sidebar-collapsed") ? "none" : "";
  });
  document.querySelector(".search-box input").addEventListener("input", event => {
    const query = event.target.value.toLowerCase();
    document.querySelectorAll(".history-item").forEach(item => {
      item.hidden = !item.textContent.toLowerCase().includes(query);
    });
  });
  document.querySelectorAll(".history-item").forEach(item => {
    item.addEventListener("click", () => {
      document.querySelectorAll(".history-item").forEach(row => row.classList.toggle("selected", row === item));
      document.getElementById("chat-title").textContent = item.textContent.trim();
    });
  });
})();