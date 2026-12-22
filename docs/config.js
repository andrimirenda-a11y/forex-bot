/* Configurazione dell'app: repository GitHub da cui leggere i dati del bot. */
window.APP_CONFIG = {
  owner: "andrimirenda-a11y",
  repo: "forex-bot",
  branch: "main",
  dataBranch: "data"   // i dati del bot stanno su un branch separato (aggiornati ogni 1-2 minuti)
};
/* Bot «🧬 Fusione» (bot/profile.py): dal 22/12/2026 è quello che l'app apre di solito (richiesta di Drew).
   Il bot base si apre con ?base nell'indirizzo (pulsante "Bot base" in alto). */
(function () {
  var fusion = !/[?&#]base\b/.test(location.search + location.hash);
  window.APP_CONFIG.profile = fusion ? "fusion" : "base";
  if (fusion) window.APP_CONFIG.dataBranch = "data-fusion";
})();
