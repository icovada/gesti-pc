// Scanner QR nativo di Telegram (solo dentro la Mini App; nel browser si usa la
// fotocamera del telefono, che apre il link dell'etichetta).
//  - [data-scansiona]: apre il vano o l'oggetto dell'etichetta.
//  - [data-metti-qui]: scansione continua; ogni oggetto letto va in questo vano.
//  - select[data-scegli-vano]: accanto compare "📷" per sceglierlo dall'etichetta.
(function () {
  const tg = window.Telegram && window.Telegram.WebApp;
  const disponibile = !!(tg && tg.initData && tg.showScanQrPopup && tg.isVersionAtLeast("6.4"));
  const codiceDa = (testo) => {
    // Le etichette contengono https://…/M/<CODICE>; accettiamo anche il solo codice.
    const m = String(testo).trim().match(/(?:\/M\/)?([0-9A-Z]{8})\/?$/i);
    return m ? m[1].toUpperCase() : null;
  };
  const vibra = (tipo) => tg.HapticFeedback && tg.HapticFeedback.notificationOccurred(tipo);

  function apri(b) {
    b.addEventListener("click", () => {
      tg.showScanQrPopup({ text: "Inquadra un'etichetta del magazzino" }, (testo) => {
        const codice = codiceDa(testo);
        if (!codice) return false; // non è un'etichetta: continua a scansionare
        const m3d = document.getElementById("m3d");
        if (m3d) window.location.hash = `vano=${codice}`; // la vista 3D lo apre (o rimanda)
        else window.location.href = `/m/${codice}`;
        return true;
      });
    });
  }

  function mettiQui(b) {
    b.addEventListener("click", () => {
      const fatti = new Set();
      const esiti = [];
      tg.showScanQrPopup({ text: "Scansiona gli oggetti da mettere qui; chiudi quando hai finito" }, (testo) => {
        const codice = codiceDa(testo);
        if (!codice || fatti.has(codice)) return false; // lo scanner rilegge lo stesso QR
        fatti.add(codice);
        fetch(b.dataset.mettiQui, {
          method: "POST",
          credentials: "same-origin",
          headers: { "X-CSRFToken": b.dataset.csrf, Accept: "application/json" },
          body: new URLSearchParams({ codice }),
        })
          .then((r) => r.json())
          .then((j) => {
            vibra(j.ok ? "success" : "error");
            esiti.push(j.messaggio);
          })
          .catch(() => vibra("error"));
        return false;
      });
      tg.onEvent("scanQrPopupClosed", function chiuso() {
        tg.offEvent("scanQrPopupClosed", chiuso);
        // Il risultato si vede nella pagina ricaricata (contenuto del vano).
        setTimeout(() => {
          if (esiti.length) tg.showAlert(esiti.join("\n"), () => window.location.reload());
        }, 600);
      });
    });
  }

  function scegliVano(select) {
    if (select.dataset.scanner) return;
    select.dataset.scanner = "1";
    const b = document.createElement("button");
    b.type = "button";
    b.className = "btn secondary scegli-3d";
    b.textContent = "📷 Scansiona il vano";
    b.addEventListener("click", () => {
      tg.showScanQrPopup({ text: "Inquadra l'etichetta del vano" }, (testo) => {
        const codice = codiceDa(testo);
        if (!codice) return false;
        if (![...select.options].some((o) => o.value === codice)) {
          vibra("error");
          return false; // non è un vano (forse un oggetto): continua
        }
        select.value = codice;
        select.dispatchEvent(new Event("change", { bubbles: true }));
        vibra("success");
        return true;
      });
    });
    select.after(b);
  }

  function prepara(root) {
    if (!disponibile) return;
    root.querySelectorAll("[data-scansiona]").forEach((b) => {
      if (b.dataset.pronto) return;
      b.dataset.pronto = "1";
      b.hidden = false;
      apri(b);
    });
    root.querySelectorAll("[data-metti-qui]").forEach((b) => {
      if (b.dataset.pronto) return;
      b.dataset.pronto = "1";
      b.hidden = false;
      mettiQui(b);
    });
    root.querySelectorAll("select[data-scegli-vano]").forEach(scegliVano);
  }

  // Anche la vista 3D lo usa per le pagine caricate nel pannello.
  window.MagazzinoScanner = { prepara, disponibile };
  prepara(document);
})();
