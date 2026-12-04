# Security Policy — SCU Fleet & Fuel Logbook

## Modello di Sicurezza
L'applicazione è progettata per essere eseguita in self-hosting dietro **Cloudflare Tunnel** e **Cloudflare Zero Trust Access**.

### 1. Autenticazione e Verifica Crittografica JWT
- In `ENV=production`, nessuna richiesta non autenticata può accedere alle rotte protette o al pannello applicativo.
- L'identità dell'utente non si basa mai sul solo header `Cf-Access-Authenticated-User-Email`: il backend verifica crittograficamente il token `Cf-Access-Jwt-Assertion` (o cookie `CF_Authorization`) scaricando le chiavi pubbliche JWKS da `https://<CF_ACCESS_TEAM_DOMAIN>/cdn-cgi/access/certs`.
- Vengono verificati: firma digitale (RS256/RS384/RS512/ES256), `iss`, `aud` (`CF_ACCESS_AUD`), `exp`, `nbf` e coerenza con l'email dichiarata.
- La modalità `MOCK_USER_EMAIL` è disabilitata a livello applicativo quando `ENV=production`.

### 2. Autorizzazione e Protezione Dati
- Controllo ruoli (`admin` vs `volunteer`) su ogni endpoint tramite dependency FastAPI (`get_current_user`, `require_admin`).
- Gli utenti disattivati (`is_active=false`) vengono bloccati con HTTP `403`, pur preservando intatto lo storico viaggi e contabile.
- Tutte le query SQL passano tramite ORM SQLAlchemy 2 con binding parametrico.

### 3. Protezione Upload & Media
- La cartella `DATA_DIR/uploads` non è mai montata come directory statica pubblica.
- Ogni immagine viene servita esclusivamente tramite `GET /api/media/{id}` previa autenticazione.
- Validazione reale del formato tramite Pillow (`Image.verify()`) e magic bytes `%PDF-` per documenti, ignorando estensione e `Content-Type` inviati dal client.
- Rimozione dei metadati EXIF potenzialmente sensibili, ridimensionamento massimo a 1200 px, nomi file generati con `uuid4` casuali e controllo anti-path-traversal (`Path.resolve().is_relative_to`).

### 4. Integrità Contabile e Audit
- Il ledger contabile (`accounting_entries`) è append-only: ogni rettifica o annullamento genera scritture di storno (`REVERSAL`) esplicite e tracciate.
- Le operazioni sensibili vengono registrate in `audit_logs`.
- I log applicativi mascherano automaticamente token e header sensibili.

### 5. Segnalazione Vulnerabilità
Non aprire issue pubbliche con dettagli exploit. Segnalare privatamente all'amministratore dell'infrastruttura SCU allegando versione, passaggi di riproduzione e log sanificati.
