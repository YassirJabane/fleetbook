![FleetBook](docs/fleetbook-banner.png)

# FleetBook

Applicazione web progressiva (PWA) self-hosted per sostituire il registro cartaceo dei viaggi, dei segmenti, dei rifornimenti e della contabilità condivisa dei veicoli utilizzati dai volontari del **Servizio Civile Universale (SCU)**.

---

## 1. Caratteristiche Principali
- **Autenticazione Zero Trust**: delegata a Cloudflare Access con verifica crittografica del JWT tramite JWKS (`Cf-Access-Jwt-Assertion`).
- **Gestione Flotta**: pensata per 2 veicoli condivisi, scalabile a N veicoli senza modifiche al database, con blocco atomico per evitare doppie prenotazioni simultanee, onboarding con chilometraggio iniziale reale e creazione/archiviazione/ripristino veicoli.
- **Viaggi Multi-Segmento e Retroattivi**: funzione **"TAPPA / CAMBIO PASSEGGERI"** per chiudere un segmento e aprirne immediatamente uno successivo variando passeggeri, destinazione e tipologia (`Lavoro` / `Personale`), più registrazione viaggi multi-segmento a posteriori.
- **Discrepanze Chilometriche**: rilevamento automatico dei chilometri mancanti con creazione di segmento placeholder non attribuito e flusso di ricostruzione amministrativa.
- **Foto Cruscotto e Scontrini**: acquisizione mobile (`capture="environment"`), compressione lato client e server (max 1200 px, WebP/JPEG), archiviazione privata dietro endpoint autenticati.
- **Motore Contabile Full-to-Full**: calcolo del costo chilometrico effettivo tra pieni completi consecutivi con `Decimal`, inclusione dei rifornimenti parziali, costi provvisori in attesa del pieno, gestione anomalie e ripartizione deterministica al centesimo tra guidatore e passeggeri nei segmenti personali (zero addebito personale nei segmenti lavorativi).
- **Ledger Immutabile e Multi-Budget per Gruppi**: movimenti contabili append-only con storni tracciati, ricostruzione saldi, pareggiamenti tra volontari, rimborsi, cassa comune e budget separati per due gruppi con gestione automatica degli utenti condivisi.
- **PWA Installabile & Coda Offline**: cache asset statici via Service Worker, consultazione offline via IndexedDB, coda operazioni offline con chiavi di idempotenza e stati espliciti (*Salvato sul dispositivo*, *In attesa di sincronizzazione*, *Sincronizzato*, *Errore di sincronizzazione*).
- **Reportistica CSV / PDF & Estratto Conto**: esportazioni filtrate per viaggi, carburante, saldi, riepilogo amministrativo ed **Estratto Conto** PDF in stile bancario con saldo progressivo per singolo volontario, budget/gruppo o flotta generale.

---

## 2. Architettura
- **Backend**: Python 3.12, FastAPI, SQLAlchemy 2, Pydantic 2, Alembic, SQLite in modalità WAL (`BEGIN IMMEDIATE` per transazioni critiche).
- **Frontend**: HTML5, CSS design system locale (tema Chiaro / Scuro / Automatico), Alpine.js e Chart.js serviti localmente (zero dipendenze CDN a runtime).
- **Infrastruttura**: singolo container Docker non-root esposto solo su `127.0.0.1:8000` e pubblicato tramite `cloudflared` (Cloudflare Tunnel + Cloudflare Access).

### Ipotesi Contabili Documentate
1. **Ripartizione ai centesimi**: la divisione di un importo tra `N` occupanti (`1 guidatore + passeggeri`) ordina gli ID utente in modo ascendente e assegna gli eventuali centesimi residui (`1 centesimo` ciascuno) ai primi `r` utenti, garantendo che la somma delle quote coincida sempre con il totale del segmento.
2. **Segmenti a cavallo di due pieni completi**: se un segmento di viaggio attraversa il chilometraggio di un pieno completo, il motore calcola la quota proporzionale dei chilometri su ciascun ciclo consolidato; se uno dei cicli interessati è in stato `ANOMALY`, l'intero segmento viene segnalato come `ANOMALY` senza generare addebiti falsamente esatti.
3. **Segmenti lavorativi (`WORK`)**: vengono registrati nel ledger con `user_id = NULL` (`WORK_CONSUMPTION`) e `reference_user_id = driver_id`, così da contabilizzare la spesa dell'ente senza generare crediti o debiti personali automatici verso i volontari.

---

## 3. Requisiti
- Server Linux con Docker Engine 24+ e Docker Compose v2 (per deploy in produzione).
- Account Cloudflare con **Cloudflare Tunnel** (`cloudflared`) e **Cloudflare Zero Trust Access** (piano Free sufficiente).
- Per sviluppo/test locale: Python 3.12.

---

## 4. Installazione e Configurazione

### 4.1 Preparazione File Ambiente
```bash
cp .env.example .env
```
Modificare `.env` impostando almeno:
- `ENV=production`
- `SECRET_KEY` (stringa casuale robusta)
- `CF_ACCESS_TEAM_DOMAIN` (es. `tuoteam.cloudflareaccess.com`)
- `CF_ACCESS_AUD` (Application Audience Tag copiato da Cloudflare Zero Trust)
- Opzionale: `TELEGRAM_BOT_TOKEN` e `TELEGRAM_CHAT_ID` per avvisi su Telegram.

Esempio `.env` di produzione:
```ini
ENV=production
APP_NAME=FleetBook
ORG_NAME=Associazione Volontari SCU
PROJECT_NAME=Progetto Mobilità 2026
SECRET_KEY=sostituisci-con-chiave-casuale-64-caratteri
DATABASE_URL=sqlite:////data/fleet.db
DATA_DIR=/data
MEDIA_DIR=/media
TZ=Europe/Rome
CF_ACCESS_TEAM_DOMAIN=mioente.cloudflareaccess.com
CF_ACCESS_AUD=a1b2c3d4e5f6...
MAX_UPLOAD_SIZE=10485760
BACKUP_RETENTION_DAYS=30
FORGOTTEN_TRIP_HOURS=12
```

---

## 5. Avvio con Docker Compose (o Arcane su Ubuntu)

Per il deploy completo su server **Ubuntu tramite Arcane** (`getarcane.app`) con pubblicazione automatica su **GitHub + GHCR** tramite [`.github/workflows/ci-publish.yml`](.github/workflows/ci-publish.yml) e [`compose.arcane.yaml`](compose.arcane.yaml), segui la guida dedicata: **[DEPLOY_ARCANE_UBUNTU.md](DEPLOY_ARCANE_UBUNTU.md)**.

Per avvio locale / standard con build diretta sull'host:
```bash
mkdir -p data/backups media
docker compose up -d --build
```
Verifica stato e healthcheck:
```bash
docker compose ps
curl -s http://127.0.0.1:8000/health
```
Nota di sicurezza: `docker-compose.yml` mappa la porta esclusivamente su `127.0.0.1:8000` per impedire accessi diretti dall'esterno bypassando Cloudflare Access.

---

## 6. Configurazione Cloudflare Tunnel e Cloudflare Access

### 6.1 Cloudflare Tunnel (`cloudflared`)
Nel pannello Cloudflare Zero Trust → **Networks → Tunnels**, creare un Public Hostname (es. `flotta.tuodominio.it`) puntando a:
- Tipo: `HTTP`
- URL: `http://127.0.0.1:8000` (se `cloudflared` gira sull'host) oppure `http://fleetbook:8000` (se sulla stessa rete Docker).

### 6.2 Cloudflare Zero Trust Access
1. Andare in **Access → Applications → Add an application → Self-hosted**.
2. Impostare il dominio `flotta.tuodominio.it`.
3. Creare una Policy (es. *Include → Emails* o *Email Domain* con l'elenco delle email dei volontari SCU autorizzati).
4. Attivare il metodo di login **One-time PIN (OTP Email)**.
5. Copiare **Application Audience (AUD) Tag** in `CF_ACCESS_AUD` e il dominio team (`<team>.cloudflareaccess.com`) in `CF_ACCESS_TEAM_DOMAIN`.
6. Riavviare il container: `docker compose up -d`.

---

## 7. Creazione Primo Amministratore (Onboarding)
1. Al primo avvio con database vuoto, aprire `https://flotta.tuodominio.it/` dopo aver superato il login Cloudflare OTP.
2. L'applicazione riconosce automaticamente l'email verificata e mostra la schermata di **Configurazione Iniziale Sistema**.
3. Inserire Nome e Cognome, nome Organizzazione/Progetto e scegliere se creare i 2 veicoli condivisi iniziali.
4. Una volta completato l'onboarding, l'endpoint di bootstrap viene bloccato permanentemente (`409 Conflict`). Da quel momento l'amministratore aggiunge gli altri volontari dalla sezione **Utenti & Audit**.

---

## 8. Backup e Ripristino

### 8.1 Esecuzione Backup Manuale
Sul server (o dentro il container):
```bash
docker compose exec fleetbook /app/backup/backup.sh
```
Oppure dall'host (con `sqlite3` installato):
```bash
DATA_DIR=./data MEDIA_DIR=./media ./backup/backup.sh
```
Lo script esegue `sqlite3 .backup` (sicuro con WAL attivo), verifica `PRAGMA integrity_check`, archivia `fleet.db`, i file in `MEDIA_DIR` e `.env` in `/data/backups/fleetbook_backup_YYYYMMDD_HHMMSS.tar.gz`, genera il file `.sha256` e applica la retention (`BACKUP_RETENTION_DAYS`).

### 8.2 Backup Automatico Giornaliero (cron sull'host)
Aggiungere con `crontab -e` (es. ogni notte alle 02:30):
```cron
30 2 * * * cd /opt/stacks/fleetbook && docker compose exec -T fleetbook /app/backup/backup.sh >> /opt/stacks/fleetbook/data/backups/cron.log 2>&1
```

### 8.3 Ripristino
```bash
docker compose stop fleetbook
DATA_DIR=./data MEDIA_DIR=./media ./backup/restore.sh ./data/backups/fleetbook_backup_YYYYMMDD_HHMMSS.tar.gz
docker compose start fleetbook
```
Lo script richiede conferma digitando `RIPRISTINA` (o `--yes`), esegue prima uno snapshot preventivo dei dati correnti e verifica `PRAGMA integrity_check` prima e dopo la copia.

---

## 9. Aggiornamenti e Migrazioni Alembic
```bash
git pull
docker compose build
docker compose up -d
```
All'avvio del container, l'entrypoint esegue automaticamente `alembic upgrade head`.
Per eseguire migrazioni manualmente in locale:
```bash
alembic upgrade head
```

---

## 10. Documentazione Sintetica API
- `GET /health`: stato applicativo e connessione DB.
- `GET /api/onboarding/status`, `POST /api/onboarding/bootstrap`: stato e bootstrap iniziale primo admin.
- `GET /api/me`: profilo utente corrente autenticato.
- `GET /api/dashboard`: stato flotta live, riepilogo personale, avvisi, riepilogo globale admin.
- `GET/POST /api/vehicles`, `PATCH /api/vehicles/{id}`, `DELETE /api/vehicles/{id}`, `POST /api/vehicles/{id}/restore`, `POST /api/vehicles/{id}/documents`, `GET /api/vehicles/anomalies`.
- `GET/POST /api/trips/start`, `POST /api/trips/retroactive`, `POST /api/trips/{id}/stop`, `POST /api/trips/{id}/end`, `POST /api/trips/{id}/cancel`, `POST /api/trips/{id}/force-close`, `POST /api/trips/anomalies/{id}/reconstruct`.
- `GET/POST /api/refuels`, `GET /api/refuels/cycles`, `POST /api/refuels/{id}/rectify`.
- `GET /api/accounting/my-summary`, `GET /api/accounting/group-summary`, `GET /api/accounting/ledger`, `POST /api/accounting/settlements`, `POST /api/accounting/reimbursements`, `POST /api/accounting/common-fund`.
- `GET/POST /api/budgets`, `PATCH/DELETE /api/budgets/{id}`, `POST /api/budgets/{id}/movements`.
- `GET/POST /api/issues`, `PATCH /api/issues/{id}`.
- `POST /api/media/upload`, `GET /api/media/{id}`.
- `GET /api/reports/{kind}` e `GET /api/reports/{kind}/{csv|pdf}` (`trips`, `fuel`, `accounting`, `statement`, `admin`).
- `GET /api/admin/audit-logs`, `GET /api/admin/notifications`, `GET/PUT /api/admin/settings`, `POST /api/admin/check-forgotten`.

In modalità `ENV=dev`, la documentazione interattiva OpenAPI è disponibile su `/api/docs`.

---

## 11. Sviluppo Locale ed Esecuzione Test
```bash
python -m venv .venv
# Windows: .venv\Scripts\activate  | Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
pytest -v
```
Per avviare il server in locale con utente mock (solo `ENV=dev`):
```bash
ENV=dev MOCK_USER_EMAIL=admin@example.com DATABASE_URL=sqlite:///./data/fleet.db DATA_DIR=./data uvicorn app.main:app --reload
```

---

## 12. Troubleshooting
- **Errore 401 "Autenticazione Cloudflare Access richiesta"**: in produzione il backend rifiuta chiamate dirette prive di `Cf-Access-Jwt-Assertion` valido. Verificare che l'accesso avvenga tramite dominio Cloudflare Access e che `CF_ACCESS_AUD` / `CF_ACCESS_TEAM_DOMAIN` siano corretti.
- **Errore 403 "Utente autenticato non censito"**: il volontario ha superato l'OTP Cloudflare ma non è ancora stato aggiunto nella scheda **Utenti & Audit** dall'amministratore.
- **Database locked in picchi concorrenti**: SQLite usa `WAL` e `busy_timeout=10000` ms + `BEGIN IMMEDIATE` sulle scritture critiche; verificare che il volume `./data` risieda su filesystem locale Linux (evitare NFS/SMB per file SQLite).
