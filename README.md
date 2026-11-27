# Samurai DB — database privato del calcio giapponese

Database personale di **J1 League, J2 League ed Emperor's Cup**: si aggiorna da solo 24/7, conserva lo storico e include una dashboard privata per l'analisi pre-partita, i pronostici statistici e il backtest dei modelli.

Costo: **0 €**. Usa solo piani gratuiti. Nessun sito pubblico, nessun utente oltre a te.

---

## Come funziona

```
 API-Football (piano free, 100 richieste/giorno)
          │
          ▼
 GitHub Actions (repository PRIVATO, gratis)   ← gira anche col PC spento
   • live    ogni 20' nelle fasce partita (13:00–21:40 ora di Tokyo)
   • update  ogni 3 ore: calendario, risultati, dettagli, classifiche,
             quote, indisponibili, trasferimenti, storico
   • backup  ogni domenica, cifrato
          │
          ▼
 Neon Postgres (free, 1 GB, privato con password + TLS)
          │
          ▼
 Dashboard Streamlit sul TUO computer (solo 127.0.0.1)
```

**Perché questa architettura:**
- Un VPS non serve: GitHub Actions esegue gli aggiornamenti gratis anche quando il tuo PC è spento.
- Il database resta sempre disponibile su Neon.
- La dashboard la apri solo quando ti serve, ed è visibile solo dal tuo computer.
- Ogni run riparte dallo stato del database. Se un run salta (ritardi di GitHub, PC spento in modalità locale), il successivo recupera ciò che manca.

### Limiti dei piani gratuiti (verificati a novembre 2026)

| Servizio | Limite | Uso stimato di questo progetto |
|---|---|---|
| API-Football Free | 100 richieste/giorno, reset alle 00:00 UTC | massimo 92 al giorno (configurabile) |
| GitHub Actions, repo privato | 2.000 minuti/mese | circa 1.300–1.400 minuti/mese |
| Neon Free | 1 GB, 100 CU-ore/mese per progetto | circa 80 CU-ore con compute a 0,25 CU |

Con 100 richieste al giorno, l'efficienza conta. Una sola richiesta scarica **20 partite complete** (eventi, formazioni, statistiche di squadra e dei giocatori). Una giornata di J1 + J2 costa quindi 1–2 richieste. Lo storico dal 2016 si completa in circa 1–2 settimane di run automatici, mentre i dati recenti vengono sempre caricati per primi.

---

## Installazione (una volta sola, circa 30 minuti)

### 1. Chiave API-Football
1. Registrati su https://dashboard.api-football.com. Non serve la carta di credito.
2. Copia la tua chiave API dalla sezione account.

### 2. Database su Neon
1. Registrati su https://neon.com e crea un progetto (regione Europa).
2. Copia la **connection string** `postgresql://...?sslmode=require`.
3. Consigliato: nelle impostazioni del compute imposta la dimensione massima a **0.25 CU**. Così il compute non supera le 100 CU-ore mensili.

### 3. Repository GitHub privato
1. Su GitHub crea un repository **privato**, ad esempio `samurai-db`.
2. Carica il codice. Il metodo più semplice è con GitHub Desktop oppure da terminale:
   ```bash
   cd samurai-db
   git init && git add . && git commit -m "Samurai DB"
   git branch -M main
   git remote add origin https://github.com/TUO_UTENTE/samurai-db.git
   git push -u origin main
   ```
   Controlla che la cartella nascosta `.github/` sia stata caricata: contiene gli aggiornamenti automatici.
3. Vai in **Settings → Secrets and variables → Actions → New repository secret** e aggiungi:
   - `DATABASE_URL`: la stringa di Neon
   - `API_FOOTBALL_KEY`: la tua chiave
   - `BACKUP_PASSPHRASE`: una password lunga per cifrare i backup (salvala anche altrove)

### 4. Primo avvio
In **Actions → update → Run workflow**: il primo run crea le tabelle, riconosce le competizioni e le stagioni e inizia a scaricare i dati. Da lì in poi tutto procede da solo.

### 5. Dashboard sul tuo PC
Serve Python 3.11 o superiore.
```bash
pip install -r requirements.txt
cp .env.example .env        # poi apri .env e incolla DATABASE_URL e API_FOOTBALL_KEY
streamlit run dashboard/app.py
```
Si apre su http://localhost:8501, raggiungibile solo dal tuo computer.

---

## Cosa trovi nella dashboard

- **Prossime partite / Partite**: calendario e risultati con ora JST e UTC, stato (anche rinviate, sospese, annullate o a tavolino), parziali del 1° e 2° tempo, supplementari, rigori, stadio e arbitro.
  - **Formazioni**: modulo, titolari, panchina, ruolo, numero, capitano, allenatore e indisponibili. Le modifiche durante la gara si vedono dalle sostituzioni negli eventi.
  - **Eventi**: gol, cartellini, sostituzioni, VAR.
  - **Statistiche** di squadra e **statistiche dei giocatori**.
  - **Pre-partita**: forma nelle ultime 5, 10 e 20 partite, casa/trasferta, gol fatti/subiti, medie di tiri, tiri in porta, corner e cartellini, % vittorie/pareggi/sconfitte, gol nel 1° e nel 2° tempo, confronti diretti, andamento delle quote.
  - **Pronostico** con il modello scelto nella barra laterale.
- **Betmaker**: scegli le partite e un profilo (prudente, equilibrato, aggressivo). Per ogni partita propone una giocata con probabilità, quota equa, valore atteso se ci sono quote, affidabilità e motivo; poi calcola la multipla.
- **Bet history**: registri le tue giocate (a mano o dal Betmaker con un clic). L'esito si calcola da solo con i risultati del database, anche a PC spento (ogni 20' durante le partite): verde vinte, rosso perse. Bilancio, ROI, % vinte, grafico del bilancio, profitto per mese, mercato e bookmaker. Esiti manuali per cashout o partite fuori database.
- **Arbitri**: tutti gli arbitri con gialli, rossi, falli e rigori a partita, più un indice di **pericolosità 1-10** (severità con i cartellini rispetto agli altri arbitri).
- **News**: infortuni e squalifiche (indisponibili dall'API + titoli), trasferimenti, allenatori, notizie, Emperor's Cup. Titoli e link da Google News, aggiornati ogni 3 ore, filtrabili per squadra.
- **Classifiche**: quella ufficiale e quella calcolata dai risultati.
- **Squadre**: medie, statistiche aggregate dei giocatori, trasferimenti.
- **Backtest**: valutazione dei modelli sulle stagioni passate.
- **Stato sistema**: richieste API usate, ultimi aggiornamenti, completezza dei dati per stagione.

## Modelli di pronostico

| Modello | Mercati |
|---|---|
| **Dixon-Coles** (predefinito) | 1X2, doppia chance, Over/Under 1.5, 2.5 e 3.5, Gol/NoGol, risultato esatto (distribuzione completa), gol e 1X2 del primo tempo, Over/Under di corner, tiri in porta e cartellini |
| Poisson attacco/difesa | come Dixon-Coles, senza la correzione per i punteggi bassi |
| Forma recente | gli stessi mercati, ricavati dalle medie delle ultime N partite |
| Elo + logit ordinale | 1X2 e doppia chance |
| Regressione logistica | 1X2, Over 2.5, Gol/NoGol |

I modelli a punteggio pesano di più le partite recenti (decadimento esponenziale). Riportano verso la media le squadre con poche partite e stimano J1, J2 e coppa insieme: le promozioni, le retrocessioni e le partite di coppa collegano le due divisioni.

Ogni pronostico mostra:
- le **probabilità**;
- i **valori attesi** (gol, corner, ecc.);
- i **dati usati** (finestra temporale e data di taglio);
- il **campione** (partite stimate e partite per squadra);
- l'**affidabilità** (alta, media o bassa, secondo il campione);
- i **dati mancanti**.

Se ci sono quote, la dashboard confronta la probabilità del modello con la **probabilità implicita del mercato** (senza margine) e calcola il valore atteso.

> Sono stime statistiche, non certezze. Nessun modello garantisce profitti.

### Backtest
Riga di comando:
```bash
python -m jdb backtest --model dixon_coles --tune "J1:2023,J2:2023" --test "J1:2024,J2:2024"
```
- **Walk-forward settimanale**: ogni previsione usa solo partite iniziate prima della settimana prevista (nessun leakage).
- I parametri si scelgono sulle stagioni di **tuning**, che devono finire **prima** delle stagioni di test. Il programma rifiuta stagioni sovrapposte.
- **Metriche**: accuratezza, Brier score e log loss per 1X2, Over 2.5 e Gol/NoGol, per competizione e per stagione, confrontate con un riferimento ingenuo.
- **ROI e yield** si calcolano solo con quote reali rilevate prima del calcio d'inizio. Lo yield è il profitto diviso per la somma puntata; il ROI è il profitto diviso per un bankroll di 100 unità. Senza quote il backtest lo dice, e non inventa niente.

### Quote storiche (facoltativo, gratis)
L'API dà le quote pre-partita da quando il sistema è attivo. Per lo storico puoi importare un CSV di quote, ad esempio i file "extra leagues" di football-data.co.uk: per quanto ne so includono la J1, ma verifica.
```bash
python -m jdb import-odds-csv JPN.csv --competition J1
```
Se un nome squadra non viene riconosciuto, il comando lo elenca. Collegalo così:
```bash
python -m jdb teams kawasaki                 # trova l'ID
python -m jdb alias-team "Kawasaki" 12       # associa il nome del CSV a quella squadra
```

---

## Note oneste sui dati

- **Mai dati inventati.** Ciò che la fonte non fornisce resta vuoto (NULL), e la pagina "Stato sistema" mostra la completezza per stagione.
- **Statistiche non fornite da API-Football**:
  - *grandi occasioni* e *calci di punizione*: le colonne esistono e restano vuote, pronte per un'eventuale seconda fonte;
  - *falli subiti*: si ricavano dai falli commessi dall'avversario.
- **Recupero**: viene salvato solo quando l'API lo comunica (spesso solo per il 2° tempo).
- **Conteggi nulli**: l'API restituisce `null` per i conteggi pari a zero, ad esempio 0 cartellini rossi. Se il blocco statistico della partita esiste, questi `null` diventano 0. Si disattiva con `STATS_NULL_AS_ZERO=0`.
- **Storico**: per le stagioni vecchie l'API può avere solo i risultati, senza formazioni o statistiche. Il sistema legge la copertura dichiarata e non spreca richieste.
- **Stagioni non coperte dal piano**: se il piano gratuito non dà accesso a qualche stagione, il sistema la segna, smette di riprovarla e te lo mostra. In quel caso l'unica alternativa è un piano a pagamento (Pro, circa 19 $/mese per 7.500 richieste/giorno). Va valutato solo se ti serve davvero.
- **Calendario 2026**: la J.League passa all'autunno-primavera. Il torneo speciale di transizione del 2026 compare come stagione "2026 speciale", la nuova come "2026/27".
- **"Live"**: significa aggiornamento ogni 20 minuti durante le partite. Il piano gratuito non permette di più. I dati completi arrivano subito dopo la fine.
- Il database non contiene dati simulati. I test usano dati finti, ma in un database separato.

## Privacy e sicurezza
- Le chiavi stanno solo in `.env` (escluso da Git) e nei Secrets di GitHub, mai nel codice.
- Neon accetta solo connessioni cifrate con password.
- Il repository deve restare **privato**.
- La dashboard ascolta solo su `127.0.0.1`.
- **Backup**: ogni settimana un dump cifrato con la tua passphrase, tenuto 35 giorni negli artifact del repository. Puoi farne anche uno locale con `./scripts/backup_locale.sh` e ripristinarlo con `./scripts/ripristina.sh FILE`.

## Alternativa 100% locale (senza cloud)
Se preferisci tenere tutto sul tuo PC o su un Raspberry Pi:
```bash
docker compose up -d
```
Avvia Postgres e l'aggiornatore, che riparte da solo a ogni accensione. Con il computer spento non si aggiorna, ma alla riaccensione recupera tutto ciò che manca, fino al budget giornaliero.

## Comandi utili
```bash
python -m jdb status                  # completezza dati e ultimi job
python -m jdb auto                    # aggiornamento completo manuale
python -m jdb upcoming --days 3       # pronostici prossime partite
python -m jdb predict 1234 --model elo --save
python -m pytest tests -q             # test (serve un Postgres locale di prova)
```

## Struttura
```
sql/            schema (tabelle, viste, indici)
jdb/            codice: api_football.py, ingest.py, sync.py, models/, predict.py, backtest.py, analysis.py
dashboard/      app Streamlit
.github/        aggiornamenti automatici, backup, test
tests/          test end-to-end su Postgres reale con un'API simulata
```

---

## Funzioni avanzate

### Gestione cassa e CLV (Bet history)
- **Impostazioni cassa**: cassa iniziale, frazione di Kelly (25% consigliato), puntata massima (% della cassa), stop-loss settimanale, puntata minima.
- Il **Betmaker** mostra la **puntata Kelly** per ogni giocata, calcolata solo con quote reali. Se lo stop-loss settimanale è raggiunto non consiglia puntate fino a lunedì.
- **CLV (Closing Line Value)**: per ogni giocata confronta la quota presa con quella di chiusura (media dei bookmaker prima del calcio d'inizio). Un CLV medio positivo nel tempo è il miglior segnale che stai giocando bene.

### Modelli
- **Ensemble**: media di Dixon-Coles, Elo e regressione logistica. Verifica nel Backtest se va meglio dei singoli.
- **Metodo di Shin** per togliere il margine dalle quote, più preciso della semplice normalizzazione.
- **Impatto degli assenti**: gli indisponibili ufficiali riducono i gol attesi della squadra in proporzione al loro peso offensivo nell'ultimo anno (massimo −30%). Se mancano portiere o difensori titolari, aumentano i gol attesi dell'avversario (massimo +15%).

### Telegram (facoltativo)
1. Su Telegram apri **@BotFather** → `/newbot` → scegli nome e username → copia il **token**.
2. Scrivi `/start` al tuo nuovo bot.
3. Nel file `.env` aggiungi `TELEGRAM_BOT_TOKEN=...`, poi nella finestra nera esegui `python -m jdb telegram-chatid`: ti mostra il tuo `chat_id`.
4. Aggiungi `TELEGRAM_CHAT_ID=...` nel `.env` e prova con `python -m jdb telegram-test`.
5. Su GitHub aggiungi gli stessi due valori come **Secrets** (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`).

Riceverai le formazioni ufficiali circa un'ora prima, le giocate di valore (modello ensemble, solo con quote reali, valore atteso ≥ 5%) e l'esito delle tue schedine.

Per pubblicare sul tuo canale: aggiungi il bot come amministratore del canale e metti `TELEGRAM_CHANNEL_ID=@nomecanale` nel `.env`. La pubblicazione avviene **solo** quando premi "Pubblica sul canale" nel Betmaker.

### Grafiche
Nel Betmaker, "Grafica per Instagram / Telegram" crea l'immagine della schedina (1080×1350) con il tuo logo. Puoi scaricarla o inviarla.

### Formazioni sul campo
Nella scheda Formazioni i titolari sono disegnati sul campo secondo il modulo.

### Dashboard dal telefono (Tailscale, gratis)
1. Installa **Tailscale** sul PC e sul telefono e accedi con lo stesso account.
2. Nel `.env` aggiungi una password: `DASHBOARD_PASSWORD=...`.
3. Avvia la dashboard con doppio clic su **`avvia_dashboard_telefono.bat`**: ti mostra l'indirizzo da aprire sul telefono.

Tailscale crea una rete privata tra i tuoi dispositivi: nessun altro può raggiungere la dashboard. Per l'uso normale sul PC c'è **`avvia_dashboard.bat`**.

### Mercati (oltre 60 per partita)
Dallo stesso modello dei gol escono tutti i mercati, quindi sono coerenti tra loro:
- **Esito**: 1X2, doppia chance, handicap 1X2 (-2, -1, +1, +2), parziale/finale, risultato esatto.
- **Gol**: Over/Under da 0.5 a 4.5, Gol/NoGol, multigol (1-2 … 7+), entrambe segnano almeno 2 o 3, prima e ultima squadra a segnare.
- **Squadre**: casa/ospite segna, Over/Under e multigol di squadra, segna in entrambi i tempi.
- **Tempi**: 1X2, Over/Under, Gol/NoGol e multigol del 1° e del 2° tempo, chi segna nel tempo, gol in entrambi i tempi, tempo con più gol.
- **Corner**: totali, per squadra, 1° e 2° tempo, 1X2 corner, almeno N corner in entrambi i tempi.
- **Marcatori** (scheda "Marcatori" del pronostico): segna sì/no anche se entra dalla panchina, doppietta, primo e ultimo marcatore. Prima delle formazioni i minuti sono stimati dalle ultime partite; quando escono le formazioni si usano titolari e panchina.

I tempi si stimano dividendo i gol attesi tra 1° e 2° tempo con la quota reale del campionato; i corner per tempo usano le statistiche per tempo (scaricate in automatico per le partite recenti, 1 richiesta a partita) e, finché non ce ne sono abbastanza, una quota media del 47% nel 1° tempo (lo dice la dashboard).

Nel Bet history tutti questi mercati si chiudono da soli. Regole: risultato ai 90' più recupero; autogol esclusi dai marcatori; giocatore che non entra in campo = selezione nulla; se un dato manca (es. eventi incompleti) la selezione resta "da confermare" e la chiudi tu.

### Tipster
Pagina **Tipster**: i pronostici di altri accanto ai nostri, con classifica (percentuale azzeccata, Brier, ROI alla quota media dei bookmaker, concordanza col modello).
- **J-pred** (predict.ropi.jp, sito giapponese di pronostici J1/J2/J3): scaricato in automatico ogni 6 ore, 2 pagine per volta.
- **Samurai DB (modello)**: il nostro pronostico salvato nello stesso momento, per un confronto alla pari.
- **Altri tipster** (account X/YouTube, blog toto予想, percentuali del voto WINNER): li aggiungi tu dalla dashboard. Dopo il fischio d'inizio non si possono più inserire né cambiare.

Se una partita di J-pred non si collega (nome giapponese sconosciuto), compare nello Stato sistema; collegala con `python -m jdb alias-jp "大宮" ID_SQUADRA` (l'ID lo trovi con `python -m jdb teams omiya`). Per scaricare subito: `python -m jdb tipsters`. Per spegnere la funzione: variabile `TIPSTERS_ENABLED=false`.
