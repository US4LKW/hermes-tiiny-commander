# Troubleshooting

## 1. `tiiny scan` Does Not Find Your Tiiny Pocket Lab
Many LANs, VLANs, or Wi-Fi APs block mDNS (`.local`) multicast discovery.
1. Check your Tiiny device IP on the device screen: **`TiinyOS -> Settings -> Network`**.
2. Enter that IP directly when prompted by the installer, or test manually:
   ```bash
   ping -c 3 <DEVICE_IP>
   tiiny connect <DEVICE_IP>
   # If device is not activated yet:
   tiiny init
   tiiny login
   tiiny status
   ```
3. Once `tiiny status` reports `Connected: True` and `Activated: True`, re-run the installer (`./install.sh` or the `curl` one-liner).

## 2. Web Installer URL Does Not Open From Another Computer
- Ensure you are using the printed `http://<lan-ip>:8787/?token=...` or `http://<hostname>.local:8787/?token=...` URL (never `127.0.0.1` from a remote machine).
- Check your host firewall (e.g., `sudo ufw allow 8787/tcp`, plus `9119/tcp` and `9120/tcp` for Dashboard and WebApp).
- Or type `q` + Enter (or press `Ctrl+C` twice within 3s) and run `./install.sh --console` directly over SSH.

## 3. Services Stop After You Close SSH
Enable systemd user lingering so user services stay running 24/7:
```bash
sudo loginctl enable-linger "$USER"
```

## 4. Interrupted Installation (`Ctrl+C` or Dropped SSH)
- If interrupted **after** Stage 7 (`COMMITTED_COMPLETE`), your installation is already finished and healthy — nothing is broken.
- If interrupted **mid-installation**, simply run:
  ```bash
  ./install.sh --mode repair
  ```
  The installer reads `~/.local/state/hermes-tiiny-installer/state.json`, checks every component, and completes setup idempotently.

## 5. Inspect Service Logs & Plugin Health
```bash
systemctl --user status tiiny-gateway.service hermes-gateway.service hermes-dashboard.service
journalctl --user -u tiiny-gateway.service -n 50 --no-pager
hermes plugins validate ~/.hermes/plugins/tiiny-integration
hermes plugins doctor tiiny-integration
hermes tiiny status
```
