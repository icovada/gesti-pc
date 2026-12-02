// Pulsanti che aprono una finestra di conferma (<dialog>).
document.addEventListener("click", (event) => {
  const trigger = event.target.closest("[data-open-dialog]");
  if (!trigger) return;
  const dialog = document.getElementById(trigger.dataset.openDialog);
  if (dialog) dialog.showModal();
});

// Pulsanti "copia": copiano data-copy negli appunti e confermano sul pulsante.
document.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-copy]");
  if (!button) return;
  const label = button.textContent;
  try {
    await navigator.clipboard.writeText(button.dataset.copy);
    button.textContent = "Copiato ✓";
  } catch (e) {
    window.prompt("Copia il link:", button.dataset.copy);
    return;
  }
  setTimeout(() => { button.textContent = label; }, 2000);
});

// Dentro Telegram i link esterni (anche webcal://) vanno aperti fuori dalla Mini App.
document.addEventListener("click", (event) => {
  const link = event.target.closest("a[data-external]");
  const g = window.GestiPC;
  if (!link || !g || !g.inTelegram) return;
  event.preventDefault();
  // openLink accetta solo http(s): per webcal:// usiamo l'equivalente https.
  g.tg.openLink(link.href.replace(/^webcal:/, "https:"));
});

// Integrazione con Telegram Mini App: tema, pulsante "indietro", espansione.
(function () {
  const tg = window.Telegram && window.Telegram.WebApp;
  // Lo script di Telegram è caricato anche nel browser: initData è vuoto fuori da Telegram.
  const inTelegram = !!(tg && tg.initData);
  window.GestiPC = { tg: tg, inTelegram: inTelegram };
  if (!inTelegram) return;

  const root = document.documentElement;
  root.classList.add("tg");
  const applyTheme = () => root.setAttribute("data-theme", tg.colorScheme === "dark" ? "dark" : "light");
  applyTheme();
  tg.onEvent("themeChanged", () => {
    applyTheme();
    document.dispatchEvent(new CustomEvent("gestipc:themechange"));
  });

  tg.ready();
  tg.expand();

  if (document.body.dataset.back) {
    tg.BackButton.show();
    tg.BackButton.onClick(() => { window.location.href = document.body.dataset.back; });
  } else {
    tg.BackButton.hide();
  }
})();
