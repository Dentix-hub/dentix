# DENTIX Local Edition — Support & Recovery Runbook

## 1. Support Channels & Remote Diagnosis

- **Primary channel:** WhatsApp + remote screen sharing via Windows **Quick Assist** or **AnyDesk** on the clinic server PC.
- **Data safety rule:** Never touch or share raw clinic patient data. Always ask the clinic admin to send the scrubbed Support Bundle ZIP (`Settings -> Backup -> Export Support Bundle`, or Start Menu -> `Export Support Logs`), which strips PII, phone numbers, National IDs, DB credentials, and `.env` keys.

---

## 2. Common Field Procedures

### A. Issuing a Trial or Perpetual License (`.dlic`)
1. Clinic admin copies Request Code (`DNTX1-...`) from Setup Wizard or `/activate` (`GET /api/v1/local/license/request-code`).
2. Eslam runs on his secure offline signing PC (NEVER commit private keys):
   - Trial (14 days):
     ```bash
     python local_edition/tools/sign_license.py sign \
       --private-key <path/to/dentix.dlic.key> \
       --request-code "DNTX1-..." \
       --customer "Clinic Name" \
       --tier clinic --type trial --trial-days 14 \
       --out license.dlic
     ```
   - Perpetual (`clinic` = 5 seats, `center` = 15 seats):
     ```bash
     python local_edition/tools/sign_license.py sign \
       --private-key <path/to/dentix.dlic.key> \
       --request-code "DNTX1-..." \
       --customer "Clinic Name" \
       --tier center --type perpetual --updates-until 2027-12-31 \
       --out license.dlic
     ```

### B. Owner Forgot Password
1. Connect to the Clinic Server PC.
2. Run Start Menu -> **DENTIX -> Reset Owner Password** (auto-prompts UAC Elevation) or:
   ```cmd
   set DENTIX_ENV_FILE=C:\ProgramData\DENTIX\config\.env
   C:\Program Files\DENTIX\python\python.exe -m backend.local.reset_owner_password
   ```
3. Unlocks the owner account, revokes active sessions, and sets the new password.

### C. Restoring to a New Clinic PC (Disaster Recovery)
1. Install fresh DENTIX Local Edition on the new PC.
2. Request the latest `.dbak` from the clinic's external drive/USB (`D:\DENTIX-Backups`) and the **Backup Key** from the clinic's printed **Recovery Sheet**.
3. Use either **Settings -> Backup -> Safe Restore** (entering the Recovery Sheet key) or run:
   ```cmd
   "C:\Program Files\DENTIX\scripts\restore_backup.cmd" "D:\DENTIX-Backups\dentix_local_....dbak" --recovery-key "<BACKUP_KEY>"
   ```
4. Issue a new `.dlic` for the new PC's Request Code if hardware mismatch > 7 days applies.

### D. Hardware Swap / Clock Rollback Banners
- **1 of 3 hardware components changed:** 2-of-3 match passes; clinic continues seamlessly.
- **2+ components changed (`hw_mismatch_grace`):** Full operation continues for 7 days (`local.hw_mismatch_since`) with a prominent Arabic banner; after day 7 writes become read-only until a new `.dlic` is issued (clinical history reads NEVER lock).
- **System clock rolled back:** Perpetual licenses keep working cleanly with a warning banner; trial expiry uses `max(wall_clock, local.clock_high_water)`.

---

## 3. Update Failure & Strict Rollback Limits

When `DENTIX-Local-Setup-X.Y.Z.exe` runs an update:
- It keeps `C:\ProgramData\DENTIX` (`config\.env`, `pgdata`, `uploads`, `backups`, `license.dlic`) completely intact.
- Before swapping code (`app` -> `app.old`, `app.new` -> `app`), it captures a verified pre-update dump at `C:\ProgramData\DENTIX\rollback\pre_update_<timestamp>.dump` and previous app copy at `rollback\prev_app`.

### CRITICAL ROLLBACK RULE:
- `rollback_last_update.cmd` is **VALID ONLY IMMEDIATELY AFTER A FAILED UPDATE** (or immediate smoke-test failure before the clinic resumes seeing patients).
- **IF THE CLINIC HAS ALREADY WORKED IN THE NEW VERSION FOR HOURS OR DAYS:**
  - **NEVER** run `rollback_last_update.cmd` or overwrite the database with `pre_update_*.dump` — doing so would **permanently erase** every patient visit, payment, treatment, and upload recorded after the update!
  - Instead: fix forward with a patched update installer, and use `pre_update_*.dump` strictly for targeted offline data inspection/recovery with Eslam's engineering assistance.
