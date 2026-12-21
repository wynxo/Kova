
(() => {
  "use strict";
  const allowed = ["deck", "studio", "mission", "focus", "flow"];
  const params = new URLSearchParams(window.location.search);
  const requested = params.get("concept") || "deck";
  const chosen = allowed.includes(requested) ? requested : "deck";
  document.querySelectorAll(".concept").forEach((section) => {
    section.style.display = section.classList.contains("concept-" + chosen) ? "" : "none";
  });
  document.querySelectorAll(".concept-picker").forEach((picker) => {
    picker.value = chosen;
    picker.addEventListener("change", () => {
      window.location.search = "?concept=" + encodeURIComponent(picker.value);
    });
  });
  const toastNode = document.querySelector(".demo-toast");
  let toastTimer;
  function toast(message) {
    toastNode.textContent = message;
    toastNode.classList.add("show");
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => toastNode.classList.remove("show"), 1700);
  }
  document.addEventListener("click", (event) => {
    const toastButton = event.target.closest("[data-toast]");
    if (toastButton) {
      event.preventDefault();
      toast(toastButton.dataset.toast);
      return;
    }
    const expand = event.target.closest("[data-expand]");
    if (expand) {
      const panel = document.getElementById("focus-trace");
      const open = panel.classList.toggle("open");
      expand.setAttribute("aria-expanded", String(open));
      return;
    }
    const tab = event.target.closest("[data-tab]");
    if (tab) {
      document.querySelectorAll("[data-tab]").forEach((item) => item.classList.toggle("active", item === tab));
      const view = document.getElementById("canvas-view");
      if (tab.dataset.tab === "source") {
        view.innerHTML = '<div class="code-block" style="width:100%;max-width:520px"><span class="accent">provider</span> = {<br>&nbsp;&nbsp;"id": "local-image-engine",<br>&nbsp;&nbsp;"capabilities": ["text-to-image", "seed", "cancel"],<br>&nbsp;&nbsp;"privacy": "local"<br>}</div>';
      } else if (tab.dataset.tab === "history") {
        view.innerHTML = '<div class="card" style="width:100%;max-width:520px"><strong>Recent versions</strong><p class="muted">v0.3 · Provider schema draft</p><p class="muted">v0.2 · UI integration sketch</p><p class="muted">v0.1 · Initial contract</p></div>';
      } else {
        view.innerHTML = '<div class="preview-window"><div class="preview-window-top"><i></i><i></i><i></i><span>kova / image providers</span></div><div class="preview-content"><div class="preview-brand"><span class="kmark small">K</span> Image providers <span class="pill live">Local-first</span></div><div class="preview-hero"><div class="eyebrow">Inference settings</div><h3>Choose where your images are made.</h3><p>Connect an installed provider. Your prompt and generated files stay in your workspace.</p></div><div class="preview-options"><div class="preview-option"><span class="preview-icon">▧</span><strong>Built-in engine</strong><small>Runs on this device</small></div><div class="preview-option"><span class="preview-icon">⌘</span><strong>Plugin provider</strong><small>Use an installed adapter</small></div><div class="preview-option"><span class="preview-icon">◈</span><strong>Model profile</strong><small>Weights and settings</small></div><div class="preview-option"><span class="preview-icon">⇄</span><strong>Test connection</strong><small>Validate before use</small></div></div><div class="preview-bottom"><span>Provider status · Ready to configure</span><span>Save profile →</span></div></div></div>';
      }
      return;
    }
    const filter = event.target.closest("[data-filter]");
    if (filter) {
      document.querySelectorAll("[data-filter]").forEach((item) => item.classList.toggle("active", item === filter));
      document.querySelectorAll("[data-status]").forEach((card) => {
        card.hidden = filter.dataset.filter !== "all" && card.dataset.status !== filter.dataset.filter;
      });
      return;
    }
    const missionCard = event.target.closest("[data-mission]");
    if (missionCard) {
      document.querySelectorAll("[data-mission]").forEach((item) => item.classList.toggle("selected", item === missionCard));
      const missions = {
        test: ["Stabilize the test suite", "A focused investigation into nondeterministic test behavior.", "Running"],
        plugin: ["Design image provider plugins", "Define one adapter contract for multiple local image engines.", "Running"],
        security: ["Review file-system access", "A command is waiting for explicit permission before execution.", "Approval required"],
        docs: ["Refresh architecture notes", "Three updated documents are ready for inspection.", "Completed"]
      };
      const data = missions[missionCard.dataset.mission];
      document.getElementById("mission-title").textContent = data[0];
      document.getElementById("mission-desc").textContent = data[1];
      document.getElementById("mission-status").textContent = data[2];
      return;
    }
    const node = event.target.closest("[data-node]");
    if (node) {
      const data = {
        "1": ["Understand request", "Define scope and preserve all existing files.", "Kova · Coordinator", "Investigation plan", "None"],
        "2": ["Inspect fixtures", "Read test setup and fake model state.", "Test analyst", "Fixture map", "Step 01"],
        "3": ["Trace shared state", "Follow request order and mutable queues.", "Debug agent", "Shared-state trace", "Step 01, 02"],
        "4": ["Reproduce failure", "Run a controlled parallel test.", "Test agent", "Reproduction report", "Step 02, 03"],
        "5": ["Prepare review", "Show evidence and proposed changes.", "Kova · Coordinator", "Review package", "Step 03, 04"]
      }[node.dataset.node];
      document.querySelectorAll("[data-node]").forEach((item) => item.classList.toggle("selected", item.dataset.node === node.dataset.node));
      ["node-title", "node-purpose", "node-agent", "node-output", "node-deps"].forEach((id, index) => {
        document.getElementById(id).textContent = data[index];
      });
      document.getElementById("node-kind").textContent = "STEP " + node.dataset.node.padStart(2, "0") + " · WORKFLOW";
      return;
    }
    const flowTab = event.target.closest("[data-flowtab]");
    if (flowTab) {
      document.querySelectorAll("[data-flowtab]").forEach((item) => item.classList.toggle("active", item === flowTab));
      toast(flowTab.dataset.flowtab.charAt(0).toUpperCase() + flowTab.dataset.flowtab.slice(1) + " view selected");
    }
  });
  document.addEventListener("submit", (event) => {
    if (!event.target.matches(".demo-composer")) return;
    event.preventDefault();
    const input = event.target.querySelector("textarea");
    const value = input.value.trim();
    if (!value) {
      toast("Write a message first");
      return;
    }
    const note = document.createElement("div");
    note.className = "user-instruction";
    const eyebrow = document.createElement("div");
    eyebrow.className = "eyebrow";
    eyebrow.textContent = "You · Just now";
    const paragraph = document.createElement("p");
    paragraph.textContent = value;
    note.append(eyebrow, paragraph);
    const target = document.querySelector(".concept-" + chosen + " .deck-thread, .concept-" + chosen + " .studio-chat, .concept-" + chosen + " .focus-reading");
    if (target) target.append(note);
    else toast("Preview message added · Not sent to a model");
    input.value = "";
    toast("Preview message added · Not sent to a model");
  });
  window.__kovaRedesignReady = true;
})();
