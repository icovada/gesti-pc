// "📷 Scansiona": dentro Telegram apre lo scanner QR nativo e porta al vano
// dell'etichetta. Nel browser il pulsante resta nascosto: si usa la fotocamera.
(function () {
  const tg = window.Telegram && window.Telegram.WebApp;
  const pulsanti = document.querySelectorAll("[data-scansiona]");
  if (!tg || !tg.initData || !tg.showScanQrPopup || !tg.isVersionAtLeast("6.4")) return;
  const vanoDa = (testo) => {
    // Le etichette contengono https://…/M/<CODICE>; accettiamo anche il solo codice.
    const m = String(testo).trim().match(/(?:\/M\/)?([0-9A-Z]{8})\/?$/i);
    return m ? m[1].toUpperCase() : null;
  };
  pulsanti.forEach((b) => {
    b.hidden = false;
    b.addEventListener("click", () => {
      tg.showScanQrPopup({ text: "Inquadra l'etichetta del vano" }, (testo) => {
        const token = vanoDa(testo);
        if (!token) return false; // non è un'etichetta: continua a scansionare
        if (document.getElementById("m3d")) {
          window.location.hash = `vano=${token}`; // la vista 3D lo apre
        } else {
          window.location.href = `/m/${token}`;
        }
        return true;
      });
    });
  });
})();
