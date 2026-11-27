/**
 * KA Bot Drop-in Shadow-DOM Floating Chat Widget
 * Usage:
 *   <script src="https://your-kabot-host/widget.js" data-bot-key="kb_pub_xxx"></script>
 */
(function initKABotWidget() {
  const currentScript = document.currentScript as HTMLScriptElement | null;
  const botKey = currentScript?.getAttribute("data-bot-key") || "";
  const rawColor = (currentScript?.getAttribute("data-color") || "#2563eb").trim();
  const color = /^#[0-9a-fA-F]{3,8}$/.test(rawColor) ? rawColor : "#2563eb";
  const scriptUrl = currentScript?.src
    ? new URL(currentScript.src)
    : new URL(window.location.href);
  const baseUrl = scriptUrl.origin;

  function mount() {
    if (document.getElementById("ka-bot-widget-host") || !document.body) return;

    const host = document.createElement("div");
    host.id = "ka-bot-widget-host";
    document.body.appendChild(host);

    const shadow = host.attachShadow({ mode: "open" });

    const style = document.createElement("style");
    style.textContent = `
      .kabot-launcher {
        position: fixed;
        bottom: 20px;
        right: 20px;
        z-index: 2147483000;
        width: 56px;
        height: 56px;
        border-radius: 9999px;
        border: none;
        background: ${color};
        color: #ffffff;
        box-shadow: 0 10px 25px rgba(15, 23, 42, 0.25);
        cursor: pointer;
        display: flex;
        align-items: center;
        justify-content: center;
        font-size: 22px;
        transition: transform 0.15s ease;
      }
      .kabot-launcher:hover {
        transform: scale(1.06);
      }
      .kabot-panel {
        position: fixed;
        bottom: 88px;
        right: 20px;
        z-index: 2147483000;
        width: min(410px, calc(100vw - 32px));
        height: min(640px, calc(100vh - 110px));
        border-radius: 16px;
        overflow: hidden;
        background: #ffffff;
        box-shadow: 0 20px 50px rgba(15, 23, 42, 0.28);
        border: 1px solid #e2e8f0;
        display: none;
      }
      .kabot-panel.open {
        display: block;
      }
      .kabot-iframe {
        width: 100%;
        height: 100%;
        border: none;
      }
    `;

    const panel = document.createElement("div");
    panel.className = "kabot-panel";

    let iframeMounted = false;
    const button = document.createElement("button");
    button.className = "kabot-launcher";
    button.setAttribute("aria-label", "Open Knowledge Assistant");
    button.textContent = "💬";

    button.addEventListener("click", () => {
      const isOpen = panel.classList.toggle("open");
      button.textContent = isOpen ? "✕" : "💬";
      if (isOpen && !iframeMounted) {
        const iframe = document.createElement("iframe");
        iframe.className = "kabot-iframe";
        iframe.src = `${baseUrl}/embed?key=${encodeURIComponent(botKey)}`;
        iframe.title = "KA Bot Chat";
        panel.appendChild(iframe);
        iframeMounted = true;
      }
    });

    shadow.appendChild(style);
    shadow.appendChild(panel);
    shadow.appendChild(button);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", mount, { once: true });
  } else {
    mount();
  }
})();
