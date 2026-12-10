/* Configurazione dell'app: repository GitHub da cui leggere i dati del bot. */
window.APP_CONFIG = {
  owner: "andrimirenda-a11y",
  repo: "forex-bot",
  branch: "main",
  dataBranch: "data"   // i dati del bot stanno su un branch separato (aggiornati ogni 1-2 minuti)
};
/* Secondo bot «🧬 Fusione» (bot/profile.py): stessa app, aperta con ?fusione nell'indirizzo. */
(function () {
  var fusion = /[?&#]fusione\b/.test(location.search + location.hash);
  window.APP_CONFIG.profile = fusion ? "fusion" : "base";
  if (fusion) window.APP_CONFIG.dataBranch = "data-fusion";
})();
