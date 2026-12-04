# FleetBook — Deploy su Ubuntu con Arcane e Pubblicazione su GitHub

Guida completa passo-passo per pubblicare **FleetBook** su **GitHub**, compilare automaticamente l'immagine Docker su **GitHub Container Registry (GHCR)** e distribuire l'applicazione su un server **Ubuntu** tramite **Arcane** (`getarcane.app`) dietro **Cloudflare Tunnel** e **Cloudflare Zero Trust Access**.

---

## Panoramica dell'Architettura

```text
PC Locale (Windows) ──git push──▶ GitHub Repository (fleetbook)
                                        │
                            GitHub Actions (ci-publish.yml)
                            1. Alembic upgrade + pytest
                            2. Build multi-arch (amd64/arm64)
                            3. Push su ghcr.io/<tuo-utente>/fleetbook:latest
                                        │
Ubuntu Server ──▶ Arcane UI (porta 3552) ──▶ Container fleetbook (127.0.0.1:8000)
                                                    ├── /data  (SQLite fleet.db + backups/)
                                                    └── /media (foto cruscotto, scontrini, PDF)
                                                    │
                                      cloudflared (Tunnel + Zero Trust OTP)
                                                    │
                                      https://flotta.tuodominio.it
```

---

## Parte 1 — Pubblicazione del Progetto su GitHub

### 1.1 Verifica dei dati esclusi prima del commit
Il file `.gitignore` del repository esclude automaticamente tutto ciò che **non deve** finire online:
- `.env` (chiavi e segreti)
- `.venv/` (ambiente virtuale Python locale)
- `data/*` e `media/*` (inclusi `data/fleet.db` e upload locali, mantenendo solo `.gitkeep`)
- `*.db`, `*.db-wal`, `*.db-shm`, `__pycache__/`, `.pytest_cache/`

In questo modo i tuoi test locali (es. email, viaggi di prova e foto locali) **non vengono caricati su GitHub**.

### 1.2 Installazione di Git (e GitHub CLI) su Windows
Se sul PC Windows non hai ancora `git`, installalo da PowerShell:

```powershell
winget install --id Git.Git -e --source winget
winget install --id GitHub.cli -e --source winget
```

Dopo l'installazione **chiudi e riapri il terminale** e imposta nome/email per i commit:

```powershell
git config --global user.name "Il Tuo Nome"
git config --global user.email "tua.email@esempio.it"
```

### 1.3 Primo push su GitHub

Dalla cartella del progetto (`c:\Users\Yassir\Desktop\Progetto Rent`):

```powershell
git init -b main
git add .
git status
```

> Controlla l'output di `git status`: assicurati che **non** compaiano `.env`, `.venv/` o `data/fleet.db`.

Se tutto è pulito, crea il primo commit:

```powershell
git commit -m "Initial commit: FleetBook"
```

**Opzione rapida con GitHub CLI (`gh`)**:

```powershell
gh auth login
gh repo create fleetbook --private --source=. --remote=origin --push
```
*(Sostituisci `--private` con `--public` se vuoi rendere pubblico il repository).*

**Oppure manualmente dal sito GitHub**:
1. Crea un nuovo repository vuoto chiamato `fleetbook` su [github.com/new](https://github.com/new) (senza README/gitignore, già presenti nel progetto).
2. Collega il remote ed esegui il push:
   ```powershell
   git remote add origin https://github.com/<TUO-UTENTE>/fleetbook.git
   git push -u origin main
   ```

### 1.4 Verifica CI e pubblicazione su GHCR
Appena il push su `main` termina, GitHub esegue automaticamente il workflow [`.github/workflows/ci-publish.yml`](.github/workflows/ci-publish.yml):
1. Esegue le migrazioni Alembic e l'intera suite `pytest -v`.
2. Costruisce l'immagine Docker (`linux/amd64` e `linux/arm64`) e la pubblica su:
   ```text
   ghcr.io/<tuo-utente-minuscolo>/fleetbook:latest
   ```
   *(Controlla nella scheda **Actions** del repository su GitHub che entrambi i job siano verdi).*

> **Nota importante se il repository è PRIVATO:**
> Le immagini GHCR legate a repository privati richiedono autenticazione per il `docker pull` su Ubuntu/Arcane:
> 1. Su GitHub vai in **Settings → Developer settings → Personal access tokens → Tokens (classic)** → **Generate new token (classic)**.
> 2. Seleziona lo scope **`read:packages`** e genera il token (`ghp_...`).
> 3. Su Arcane vai in **Settings → Registries** e aggiungi il registry `ghcr.io` con il tuo username GitHub e il token appena creato (oppure esegui `docker login ghcr.io -u <tuo-utente>` sul server Ubuntu).
> Se invece il pacchetto GHCR è impostato su **Public** (nelle impostazioni del Package su GitHub → *Package settings → Change visibility*), non serve alcun login.

---

## Parte 2 — Preparazione di Ubuntu e Arcane

### 2.1 Installazione Docker Engine su Ubuntu (se non già installato)

```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER
newgrp docker
docker --version
docker compose version
```

### 2.2 Installazione di Arcane su Ubuntu (se non già installato)

1. Crea la directory per Arcane e per gli stack Docker Compose:
   ```bash
   mkdir -p ~/arcane
   sudo mkdir -p /opt/stacks
   sudo chown -R $USER:$USER /opt/stacks
   cd ~/arcane
   ```
2. Genera la chiave di cifratura di Arcane:
   ```bash
   openssl rand -hex 32
   ```
3. Crea il file `~/arcane/compose.yaml`:
   ```yaml
   services:
     arcane:
       image: ghcr.io/getarcaneapp/manager:latest
       container_name: arcane
       restart: unless-stopped
       ports:
         - "3552:3552"
       volumes:
         - /var/run/docker.sock:/var/run/docker.sock
         - arcane-data:/app/data
         - /opt/stacks:/opt/stacks
       environment:
         - ARCANE_APP_URL=http://<IP-DEL-SERVER-UBUNTU>:3552
         - PUID=1000
         - PGID=1000
         - ARCANE_ENCRYPTION_KEY=<CHIAVE-GENERATA-CON-OPENSSL>
         - ARCANE_PROJECTS_DIRECTORY=/opt/stacks
         - TZ=Europe/Rome
       cgroup: host
       healthcheck:
         test: ["CMD", "./arcane", "health", "--timeout", "2s"]
         interval: 10s
         timeout: 3s
         retries: 5
         start_period: 15s

   volumes:
     arcane-data:
   ```
4. Avvia Arcane e recupera la password iniziale:
   ```bash
   docker compose up -d
   docker compose cp arcane:/app/data/initial-admin-password -
   ```
5. Apri `http://<IP-DEL-SERVER-UBUNTU>:3552`, accedi con utente `arcane` + password stampata sopra e imposta subito la tua password definitiva.

### 2.3 Preparazione cartelle `data` e `media` su Ubuntu (OBBLIGATORIO)

Per sicurezza il container applicativo gira come utente non-root `appuser` con **UID `10001` e GID `10001`** (definito nel `Dockerfile`).  
Crea le due cartelle del progetto (`data` per SQLite/backup e `media` per foto/documenti) e assegna i permessi corretti prima di avviare lo stack in Arcane:

```bash
sudo mkdir -p /opt/stacks/fleetbook/data/backups /opt/stacks/fleetbook/media
sudo chown -R 10001:10001 /opt/stacks/fleetbook/data /opt/stacks/fleetbook/media
```

> Se salti questo passaggio, SQLite o il salvataggio delle foto falliranno con `Permission denied` su `/data` o `/media`.

Genera anche una `SECRET_KEY` sicura per FleetBook:

```bash
openssl rand -hex 32
```

---

## Parte 3 — Deploy di FleetBook in Arcane

Puoi scegliere tra **Opzione A** (più veloce, usando l'immagine GHCR pronta) oppure **Opzione B** (Git Sync automatico dal tuo repository GitHub).

### Opzione A — Creazione Project in Arcane con immagine GHCR (Consigliata)

1. Nella UI di Arcane vai su **Projects → Create Project**.
2. Nome progetto: `fleetbook` *(così Arcane crea lo stack in `/opt/stacks/fleetbook/`, allineato a `./data` e `./media`)*.
3. Nel riquadro **Compose** (`compose.yaml`), incolla il contenuto di [`compose.arcane.yaml`](compose.arcane.yaml) sostituendo `tuo-utente` nella riga `image: ghcr.io/tuo-utente/fleetbook:latest` con il tuo username GitHub in minuscolo.
4. Nel riquadro **Environment / `.env`** di Arcane incolla queste 3 variabili:

```ini
# Incolla qui la chiave generata con: openssl rand -hex 32
SECRET_KEY=<chiave-casuale-64-caratteri>

# Cloudflare Zero Trust Access (vedi Parte 4)
CF_ACCESS_TEAM_DOMAIN=<iltuoteam>.cloudflareaccess.com
CF_ACCESS_AUD=<application-audience-tag-da-cloudflare>
```

5. Clicca **Deploy / Up**.
6. Attendi che lo stato diventi **Running (Healthy)** e verifica su Ubuntu:
   ```bash
   curl -s http://127.0.0.1:8000/health
   ```
   Risposta attesa: `{"status":"ok","database":"ok",...}` (`200 OK`).

### Opzione B — Deploy con Arcane Git Sync (GitOps)

Se preferisci sincronizzare il file Compose direttamente dal repository GitHub:
1. In Arcane apri **Git Repositories** (o **Projects → Import from Git**) e collega `https://github.com/<tuo-utente>/fleetbook.git` (branch `main`).
   - Se il repository è privato, aggiungi un GitHub Personal Access Token con permessi `repo` (o `Contents: Read-only` per fine-grained token).
2. Come file Compose seleziona:
   - `compose.arcane.yaml` se vuoi scaricare l'immagine già compilata da GHCR (molto veloce e leggero sul server Ubuntu), **oppure**
   - `docker-compose.yml` se vuoi che Ubuntu compili localmente l'immagine Docker dal `Dockerfile`.
3. Inserisci le variabili `.env` nella configurazione del Project su Arcane (le stesse viste sopra) e attiva il sync/deploy.

---

## Parte 4 — Collegamento Cloudflare Tunnel e Cloudflare Access

`compose.arcane.yaml` espone la porta standard `8000:8000` (se usi un firewall su Ubuntu come `ufw`, non aprire la `8000` verso l'esterno: lascia passare il traffico pubblico solo tramite Cloudflare Tunnel).

### 4.1 Collegare Cloudflare Tunnel (`cloudflared`)
Scegli il caso corrispondente alla tua installazione su Ubuntu:

- **Caso 1 — `cloudflared` installato direttamente come servizio su Ubuntu**:
  Nel pannello Cloudflare Zero Trust (**Networks → Tunnels → Public Hostname**):
  - **Subdomain / Domain**: `flotta.tuodominio.it`
  - **Type**: `HTTP`
  - **URL**: `http://127.0.0.1:8000` (oppure `http://localhost:8000`)

- **Caso 2 — `cloudflared` gira in un altro container Docker su Ubuntu (es. gestito da Arcane)**:
  Puoi puntare il Tunnel all'IP/gateway dell'host oppure mettere i due container nella stessa rete Docker e usare `http://fleetbook:8000`.

### 4.2 Configurare Cloudflare Zero Trust Access (Login OTP Email)
1. In Cloudflare Zero Trust vai su **Access → Applications → Add an application → Self-hosted**.
2. Imposta il dominio pubblico (es. `flotta.tuodominio.it`).
3. Crea una Policy (es. `Volontari SCU`) con azione **Allow** e regola **Include → Emails** (inserendo gli indirizzi email autorizzati) oppure **Emails ending in** se usate un dominio istituzionale.
4. Nella sezione Authentication abilita **One-time PIN**.
5. Salva l'applicazione e copia:
   - **Application Audience (AUD) Tag** → incollalo in `CF_ACCESS_AUD` nelle variabili `.env` di Arcane.
   - Il tuo **Team Domain** (`<iltuoteam>.cloudflareaccess.com`, visibile in *Settings → Custom Pages / General*) → incollalo in `CF_ACCESS_TEAM_DOMAIN`.
6. Riavvia lo stack in Arcane per applicare le variabili.

---

## Parte 5 — Primo Avvio, Aggiornamenti e Backup su Ubuntu

### 5.1 Onboarding Primo Amministratore
1. Apri `https://flotta.tuodominio.it/` dal browser o dallo smartphone.
2. Completa il login con codice OTP inviato via email da Cloudflare Access.
3. Si aprirà la schermata guidata di **Configurazione Iniziale Sistema (Onboarding)**:
   - Inserisci il tuo Nome e Cognome (verrai creato come primo `admin`).
   - Imposta Organizzazione, Progetto e i **veicoli iniziali** con il loro **chilometraggio reale attuale** (così il primo viaggio non genererà false anomalie chilometriche rispetto a 0 km).
4. Dopo la conferma, aggiungi gli altri volontari dalla scheda **Utenti & Audit** e installa l'app su smartphone come **PWA** (*Aggiungi a schermata Home*).

### 5.2 Aggiornamento dell'Applicazione
Quando modifichi il codice sul PC:
1. Fai `git add .`, `git commit -m "..."` e `git push`.
2. Attendi il completamento verde di GitHub Actions (~1–2 minuti).
3. In Arcane apri il progetto `fleetbook` e clicca **Pull & Redeploy** (oppure attiva gli aggiornamenti automatici / watch di Arcane se preferisci).
4. All'avvio del nuovo container, `alembic upgrade head` aggiorna automaticamente lo schema di `/data/fleet.db` prima di avviare Uvicorn.

### 5.3 Backup Automatico su Ubuntu (`cron`) e Restore

Esegui un test manuale del backup (archivia insieme `fleet.db` da `/data` e tutte le foto/PDF da `/media`):

```bash
docker exec fleetbook /app/backup/backup.sh
ls -lh /opt/stacks/fleetbook/data/backups/
```

Configura il backup automatico giornaliero alle 02:30 di notte aprendo `crontab -e` sull'host Ubuntu:

```cron
30 2 * * * docker exec fleetbook /app/backup/backup.sh >> /opt/stacks/fleetbook/data/backups/cron.log 2>&1
```

Per ripristinare un archivio `.tar.gz` in caso di necessità:
1. Ferma il progetto `fleetbook` da Arcane (o `docker stop fleetbook`).
2. Estrai e ripristina con lo script `backup/restore.sh` (passando `DATA_DIR` e `MEDIA_DIR` separati, e riassegnando `10001:10001` al termine):
   ```bash
   sudo DATA_DIR=/opt/stacks/fleetbook/data MEDIA_DIR=/opt/stacks/fleetbook/media \
     /opt/stacks/fleetbook/backup/restore.sh /opt/stacks/fleetbook/data/backups/fleetbook_backup_YYYYMMDD_HHMMSS.tar.gz
   sudo chown -R 10001:10001 /opt/stacks/fleetbook/data /opt/stacks/fleetbook/media
   ```
3. Riavvia il progetto da Arcane.

---

## Troubleshooting Ubuntu / Arcane

- **Container in crash loop con `Permission denied: '/data/fleet.db'` o su `/media`**:
  Le cartelle `/opt/stacks/fleetbook/data` e `/opt/stacks/fleetbook/media` sull'host appartengono a `root` anziché a `10001`. Esegui `sudo chown -R 10001:10001 /opt/stacks/fleetbook/data /opt/stacks/fleetbook/media` e riavvia lo stack in Arcane.
- **Arcane non scarica l'immagine `ghcr.io/...` (`denied` o `unauthorized`)**:
  Il repository GitHub è privato e il package GHCR eredita la visibilità privata. Aggiungi il registry `ghcr.io` in Arcane (**Settings → Registries**) usando un GitHub PAT `read:packages`, oppure rendi pubblico il package GHCR su GitHub.
- **Errore `401` aprendo il sito**:
  Verifica che `CF_ACCESS_AUD` e `CF_ACCESS_TEAM_DOMAIN` nelle env di Arcane corrispondano esattamente all'applicazione Self-hosted creata in Cloudflare Zero Trust e che il traffico passi dal dominio protetto da Cloudflare Access.
- **Errore `403 Utente non abilitato`**:
  L'utente ha superato il login OTP di Cloudflare ma non è ancora stato censito in **Utenti & Audit** dall'amministratore.
