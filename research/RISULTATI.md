# Diario della ricerca (per non perdere quello che si è già provato)
Regola: idee scritte prima dei risultati; sviluppo 2018-22, verifica 2023-24, conferma 2025-26 aperta una volta sola; costi veri;
si adotta solo se migliora guadagno a settimana e guadagno/calo in sviluppo E verifica, con t >= 2,5. Circa 2.080 prove fino al 18/12/2026.

In uso: breakout di Londra su US500, US30, GER40; livelli giornalieri (V4); nella Fusione anche il metodo di Nunzio sulle valute.
Riferimento Londra+V4: circa 0,43 R a settimana in sviluppo, 0,75 in verifica, 0,60 in conferma.

Bocciate: sorprese delle notizie al minuto; ICT, FVG, order block, VWAP, figure di candele; aggiunte in guadagno (buone solo nel 2022);
tenere la notte; ordine stop sul bordo del range; rientri; shock dello yen e simili (spariti nel 2023-24); 5 idee su Bitcoin;
strategia PDF di Drew (valute -126R, BTC -202R, DAX +43R ma debole, S&P +22R).

22/12/2026, "mercato a zig-zag" (ER 20 giorni sotto la mediana di 250): bocciate tutte e quattro. Conferma non aperta.
Sistema di oggi: sviluppo 0,371 R/sett, verifica 0,595 (solo Londra, su candele orarie).
A salto le pro-trend nei giorni a zig-zag: 0,098 / 0,264. B aggiungo le contro trend: 0,404 / 0,680 ma t 0,38 / 0,53 e più calo in sviluppo.
C solo contro trend a zig-zag: 0,173 / 0,295. D scelgo il tipo che va meglio nelle ultime 40: 0,139 / 0,294.

23/12/2026, uscite (tutte minuto per minuto, costi veri; R totali 2018-22 / 2023-24):
Indici, oggi (da 1,5R, 1R dietro) +79 / +63. Protezione da 1R +57 / +47, da 0,5R +50 / +22. Modello che prevede il calo +28 / +35.
Indici, ristudio ogni 2 minuti con 300 casi simili: soglia 0,05R +19 / -3; soglia 0,20R +61 / +45. La soglia 0,20R è nella Fusione
perché l'ha voluta Drew; il bot base tiene la regola normale per confronto (nello storico: rs_moved).
Valute (Nunzio, 5.108 operazioni con minuti completi): scatti ogni 15 pip senza tetto -154 / -54 (in uso, voluta da Drew); tetto 50 pip
-175 / -66; stop che insegue a 5 pip -201 / -82, a 10 -168 / -62, a 15 -168 / -60; ristudio soglia 0,20R -173 / -60. Tutte in perdita.
Take profit mobile secondo EMA20 (candele orarie): valute -196 / -118 contro -238 / -98; indici +83 / +58 contro +92 / +62.

27/12/2026, giro settimanale: nessuna prova nuova (nessuna informazione nuova da usare). Corretto un errore: il 25/12 (mercato chiuso)
il bot usava i pochi prezzi di festa; USD/CHF chiusa a -10 pip senza toccare lo stop vero. Ora Natale e Capodanno non contano.

28/12/2026, giro settimanale: nessuna prova nuova. Idea "salto la settimana di Natale" non verificabile (nella verifica dopo il 31/03/2026
non c'è nessun Natale): non provata. Annullate le operazioni nate o chiuse con i prezzi di festa prima della correzione del 27/12
(studio AUD/USD -1,00R nel bot base, USD/CHF -0,53R nella Fusione): tolte da storico ed esame, saldo rimesso, tenute in state.annullate_festa.

28/12/2026, DAX aperto solo nella Fusione: rottura falsa. Due ore sballate del 24/12 avevano azzerato la correzione tra prezzo live e
storico (circa 40 punti). Ora mediana delle ultime 7 ore senza le ore strane, e se non è chiaro resta l'ultimo valore buono.

28/12/2026, due sicurezze sugli indici: se la correzione del prezzo live non è sicura si aspetta la candela vera; ogni apertura nata col
prezzo live si ricontrolla con la candela vera e, se la rottura non c'era, si chiude subito (nello storico: false_break).

28/12/2026, prezzo live o candela vera? (indici, al minuto, 1.863 rotture, R 2018-22 / 2023-24)
Entrare a +0 min 53/49, +1 46/48, +5 65/69 (caso, non usato), +10 49/49, +15 27/42: 10 minuti di attesa costano poco.
Correzione non sicura: aprire subito e ricontrollare 17/40, aspettare 49/49 -> si aspetta.
Errore normale (circa 6 punti): false tenute 53/57, false chiuse a +15 39/52, aspetto solo se vicino al livello 50/59 e false da 217 a 4
-> adottata l'ultima (main.too_close). Il ricontrollo resta come rete di sicurezza. 2025-26 non aperto.

28/12/2026, valute col metodo di Nunzio: tolte dal conto della Fusione, d'accordo con Drew (14 operazioni dal vivo, -1,51 EUR; -154R / -54R
nelle prove). Restano sulla carta con le stesse regole (study.json, strategy "nunzio"). Per rimetterle: nunzio.ON_ACCOUNT = True.

28/12/2026 sera: Drew le rivuole sul conto della Fusione ("fusione e' importante perche' entrambe le cose"). ON_ACCOUNT = True, rischio a meta'
come prima. Non riproporre di toglierle prima di 30 operazioni chiuse.

31/12/2026: ristudio anche nel bot base, solo sul DAX, voluto da Dre (dal vivo 2 volte su 2 la Fusione ha fatto meglio sul DAX: +5,52 contro
+4,48 EUR e -2,28 contro -4,17 EUR; nelle prove resta sotto la regola normale). S&P 500 e Dow Jones del base restano normali.

Regola valute (fissata il 17/12/2026, non cambiarla): contare le rotture di Londra sulla carta sulle 7 valute dal 25/11/2026, doppioni
dei due bot una volta sola; con almeno 60 operazioni e media >= +0,15R si propongono sul conto della Fusione a rischio 0,5%.
