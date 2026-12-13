# Backend on an Oracle Cloud "Always Free" VM

An alternative to Render (`deployment-plan.md` section 2) when you want a free host. The frontend still goes on Vercel and the schedule stays on GitHub Actions. Only the place the backend runs changes.

```
Vercel (frontend proxy) ──Bearer API_TOKEN──► https://<ip>.sslip.io ──Caddy──► uvicorn :8000  (one VM)
GitHub Actions cron ──────Bearer API_TOKEN──►        SQLite + Chroma in /var/lib/groww
```

Free tiers change. Check Oracle's current Always Free limits before you start.

## 1. Create the VM

1. Create an Oracle Cloud account (it asks for a card to verify you; Always Free resources are not charged).
2. **Compute → Instances → Create instance.** Image: **Ubuntu 24.04** (or 22.04). Shape: **Ampere A1 (ARM)**, 2 OCPU and 12 GB RAM is plenty (the free allowance is up to 4 OCPU and 24 GB). If "out of capacity", try another availability domain or try again later. The small AMD `E2.1.Micro` (1 GB) also works with swap but is slow.
3. Add your SSH public key (or let Oracle generate one and download it). Note the **public IP**.
4. **Open ports 80 and 443:** Networking → Virtual cloud networks → your VCN → Security Lists → Default → **Add Ingress Rules**: source `0.0.0.0/0`, TCP, destination ports `80,443` (two rules or `80,443`). The script opens the VM's own firewall; this console rule is separate and cannot be scripted from inside the VM.

## 2. Run the script

```
ssh ubuntu@<public-ip>
curl -fsSL https://raw.githubusercontent.com/n21jindal-maker/CapstoneProject/main/scripts/oracle/setup.sh -o setup.sh
sudo bash setup.sh
```

It takes about 5 to 10 minutes. It installs the packages, Python 3.12 (through `uv`), the dependencies, the pinned embedding model, a `groww` systemd service, Caddy for HTTPS, a firewall rule and a daily backup. It prints your **`BACKEND_URL`** and **`API_TOKEN`** at the end.

With your own domain: point an `A` record at the IP, then `sudo DOMAIN=api.example.com bash setup.sh`. Without one, the script uses `<ip-with-dashes>.sslip.io`, a free name that resolves to the IP, so HTTPS works.

## 3. Fill in the keys

```
sudo nano /etc/groww/backend.env      # OPENAI_API_KEY, GEMINI_API_KEY, MCP_SERVER_URL, GOOGLE_DOCS_DOCUMENT_ID, GMAIL_DRAFT_TO
sudo systemctl restart groww
```

`API_TOKEN` and `HASH_SECRET` are already generated. **Never change `HASH_SECRET`** (it keys the review dedup hash). The file is readable only by root and the service user.

## 4. Verify

```
curl https://<BACKEND_URL>/healthz                                   # {"status":"ok","model":"ready"}
curl -H "Authorization: Bearer <API_TOKEN>" https://<BACKEND_URL>/api/sources   # 11 sources
sudo journalctl -u groww -f                                          # live logs
```

Then continue with `deployment-plan.md` section 3 (Vercel) and section 4 (GitHub secrets `BACKEND_URL`, `API_TOKEN`), using the values the script printed. Section 4's first ingestion and weekly preview work the same.

## 5. Updating and operating

| Task | Command |
|---|---|
| Deploy the latest code | `sudo bash setup.sh` again (pulls `main`, reinstalls, restarts; keeps your settings file). Avoid Monday 08:00 to 10:00 IST. |
| Restart / stop | `sudo systemctl restart groww` / `stop groww` |
| Logs | `sudo journalctl -u groww -n 200` |
| Backups | `/var/backups/groww/` (SQLite copy and Chroma archive each night, 14 kept). Copy them off the VM now and then. |
| Restore | Stop the service, copy `db-<date>.sqlite` to `/var/lib/groww/groww_loop.db`, untar the Chroma archive into `/var/lib/groww`, fix ownership (`chown -R groww:groww`), start. |
| Rotate `API_TOKEN` | Edit `/etc/groww/backend.env`, restart, then update Vercel and the GitHub secret. |

## 6. Limits

- One VM, one disk, no failover. An Oracle reclaim of an idle free instance is possible; keep it in use and keep backups off the VM.
- Free VMs are for light use. The weekly pipeline and a few questions a day are well within it.
- Never run two copies of the backend against the same data.
