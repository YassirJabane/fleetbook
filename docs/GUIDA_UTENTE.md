# Guida Completa per gli Utenti — FleetBook

Benvenuto su **FleetBook**, l'app per gestire viaggi, chilometri, rifornimenti, foto di controllo, soglie di noleggio e saldi condivisi tra i gruppi in modo trasparente.

---

## 1. Primo Accesso (Cloudflare Access 2FA)
1. Apri l'indirizzo di **FleetBook** dal browser del telefono o del PC.
2. Inserisci la tua **email autorizzata** nella schermata Cloudflare Access.
3. Controlla la tua casella email e inserisci il **codice PIN monouso (OTP)** ricevuto.
4. Una volta entrato, atterri automaticamente sulla dashboard del tuo **Account Gruppo** (se assegnato), oppure su `Vista globale`.

> **Nota:** Se vedi un messaggio che il tuo utente non è abilitato dopo il codice email, chiedi a un Amministratore di verificare che la tua email sia salvata in **Utenti & Audit**.

---

## 2. Installare FleetBook come App (PWA) & Attivare le Notifiche
Per usarla in auto come una vera app e ricevere gli avvisi push sul telefono:

### Su Android (Samsung Internet / Chrome — es. Galaxy S21 Ultra)
1. Apri FleetBook in Chrome o Samsung Internet.
2. Tocca il menu **⋮** (o l'icona **Installa** / download nella barra) → **Aggiungi a schermata Home** → **Installa**.
3. Apri **FleetBook** dalla nuova icona sulla Home.

### Su iPhone / iPad (Safari)
1. Apri FleetBook in **Safari**.
2. Tocca **Condividi** (quadrato con freccia verso l'alto) → **Aggiungi alla schermata Home**.
3. **Importante:** su iOS le notifiche funzionano *solo* se apri l'app dall'icona salvata nella Home (non da una scheda normale di Safari).

### Attivare le Notifiche Push
1. Vai in **Altro → Area Personale** (su PC è nella sidebar in basso a sinistra).
2. Nel riquadro **Notifiche Push (PWA)** premi **Attiva notifiche** e concedi il permesso.
3. Premi **Invia notifica di test** per verificare subito che l'avviso arrivi sul dispositivo.

**Cosa viene notificato automaticamente:**
- Viaggi rimasti aperti troppo a lungo (possibile dimenticanza)
- Nuove segnalazioni di guasti o danni sui veicoli
- Discrepanze / buchi chilometrici rilevati
- Rifornimenti con anomalie sul ciclo pieno-pieno
- Nuovi pareggiamenti registrati a tuo favore/carico

---

## 3. Come Usare l'App da Telefono
In basso trovi una barra rapida a 5 voci:
- **Home**: stato veicoli del gruppo attivo, viaggio in corso, riepilogo personale.
- **Viaggi**: storico completo e filtri per veicolo/tipo.
- **`+` (Tasto centrale blu)**: apre le **Azioni Rapide** con un tocco:
  - *Inizia Viaggio*
  - *Viaggio a Posteriori*
  - *Registra Rifornimento*
  - *Segnala Guasto*
- **Saldi**: situazione crediti/debiti, pareggiamenti e movimenti del gruppo attivo.
- **Altro**: Rifornimenti & Cicli, Flotta Veicoli, Revisione Foto, Report & PDF, Manutenzione, Area Personale e (per admin) Utenti & Audit.

> **Tip:** Per vedere rapidamente i dettagli, i documenti (assicurazione/libretto) e lo storico viaggi di una macchina, tocca l'intestazione della card dell'auto nella **Home**.

---

## 4. Registrare un Viaggio passo-passo

### A) Prima di partire — **Inizia Viaggio**
1. Premi **`+` → Inizia Viaggio** (oppure **Inizia viaggio** sulla card del veicolo).
2. **Veicolo**: controlla che l'auto selezionata corrisponda a quella reale.
3. **Guidatore**: *non viene mai preselezionato da solo* per evitare errori. Scegli chi guida dal menu (o tocca **Io**).
   - I nomi in **blu** appartengono al gruppo attuale; i nomi in **arancione** appartengono a un altro gruppo.
4. **Chilometraggio attuale cruscotto**: leggi il contachilometri dell'auto e inseriscilo.
5. **Modalità viaggio** (slider):
   - **Lavoro**: nessun addebito personale; il consumo è registrato a carico del progetto/ente.
   - **Svago**: il costo carburante viene diviso in parti uguali tra **guidatore + passeggeri** selezionati.
6. **Passeggeri**: tocca i chip delle persone a bordo (puoi includere anche persone di altri gruppi).
7. **Foto cruscotto iniziale**: scegli **Scatta foto** (apre la fotocamera) oppure **Galleria** (scegli una foto già scattata).
8. Tocca **Conferma Inizio Viaggio**.

### B) A metà percorso — **Tappa / Cambio passeggeri**
Se scende o sale qualcuno, oppure passi da *Lavoro* a *Svago* (o viceversa):
1. Nella card **Viaggi Attivi** tocca **Tappa / Cambio passeggeri**.
2. Inserisci i km attuali alla sosta, la prossima destinazione e i nuovi passeggeri.
3. FleetBook chiude il primo segmento e apre subito il secondo nello stesso viaggio.

### C) All'arrivo — **Termina viaggio**
1. Nella card **Viaggi Attivi** tocca **Termina viaggio**.
2. Inserisci il **chilometraggio finale** e allega la **foto cruscotto finale** (fotocamera o galleria).
3. Se c'è stato un problema sull'auto, spunta l'apposita casella o apri **Segnala Guasto**.

### D) Hai dimenticato di avviare il viaggio? — **+ Viaggio a posteriori**
Se il viaggio è già finito:
1. Apri **`+` → Viaggio a Posteriori** (o il pulsante in alto su Dashboard / Viaggi).
2. Scegli **Veicolo**, **Guidatore**, orari e aggiungi uno o più segmenti (`Partenza`, `Destinazione`, `Km iniziali`, `Km finali`, passeggeri).
3. Puoi anche cambiare il **Guidatore** su viaggi già avviati o conclusi direttamente dal menu a tendina sulla card del viaggio.

---

## 5. Rifornimenti (Metodo Full-to-Full)
FleetBook usa il metodo **Pieno-a-Pieno** per calcolare con esattezza matematica il costo reale al chilometro (€/km):
1. Quando fai rifornimento, apri **`+` → Registra Rifornimento** (o **Rifornimento** sulla card dell'auto).
2. Seleziona se è un **Pieno completo** (consigliato ogni volta che riempi fino allo scatto) oppure **Rabbocco parziale**.
3. Inserisci **Chilometraggio**, **Importo pagato (€)**, **Litri erogati** e allega la foto di **scontrino o pompa** (fotocamera o galleria).
4. Finché non viene chiuso il pieno successivo, i viaggi recenti mostrano un costo provvisorio; al pieno completo successivo tutti i segmenti del ciclo vengono **consolidati al centesimo**.

---

## 6. Gruppi Separati, Saldi, Pareggiamenti e Soglia Km Rent
- **Account Gruppo**: dal selettore in alto (o in sidebar su PC) puoi passare tra il tuo gruppo (es. *Stellenbosch*), altri gruppi o **Vista globale**. Ogni gruppo tiene separati viaggi, veicoli assegnati, rifornimenti e contabilità del gruppo.
- **Area Personale**: è sempre unica tra tutti i gruppi e mostra il tuo riepilogo globale complessivo (saldo netto totale, km personali e crediti/debiti in tutti i gruppi), il tema (`Auto` / `Chiaro` / `Scuro`), le notifiche push e la guida rapida.
- **Pareggiamenti**: nella sezione **Saldi** puoi vedere quanto devi dare o ricevere da ciascun partecipante e registrare un passaggio di soldi (**Registra Pareggiamento**), oppure scaricare il tuo **Estratto Conto PDF**.
- **Chip Km Noleggio (Rent)**: sulle auto in noleggio vedrai un chip colorato accanto al nome:
  - Verde (`... km rimasti`): sei dentro i km consentiti dal contratto fino ad oggi.
  - Giallo: ti stai avvicinando al limite (≥ 85%).
  - Rosso (`Eccedenza +... km`): stai superando la quota giornaliera accumulata.

---

## 7. Uso Offline (Senza Rete in Garage / Strada)
Se sei senza connessione internet:
- Puoi comunque consultare i dati già caricati.
- Se avvii un rifornimento o un'operazione offline compatibile, viene salvata in **Coda Sincronizzazione** su **Area Personale** con chiavi di sicurezza anti-duplicazione.
- Appena torna la rete (o premendo **Sincronizza ora**), FleetBook invia automaticamente i dati al server.

---

## 8. Note Rapide per Amministratori
Dalle sezioni **Flotta Veicoli**, **Revisione Foto**, **Saldi** e **Utenti & Audit** puoi:
- Impostare su ogni veicolo la **Data inizio rent**, i **Km giornalieri contratto** e gli eventuali **Km iniziali noleggio** (lasciando vuoto quest'ultimo campo, viene preso automaticamente dal primo viaggio dalla data di inizio rent).
- Gestire **Account Gruppo** (assegnando veicoli e volontari; al login ogni utente atterra sul proprio gruppo principale).
- Ricostruire buchi chilometrici rilevati automaticamente, rettificare rifornimenti errati in modo tracciato, verificare o segnalare le foto dei cruscotti ed esportare report **CSV / PDF**.
