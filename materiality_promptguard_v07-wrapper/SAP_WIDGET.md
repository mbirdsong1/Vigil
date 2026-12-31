# Vigil widget in SAP S/4HANA

## Preview on your computer
Run `start_vigil.bat` once (creates the database), then `start_widget.bat`.
Open http://127.0.0.1:8001/widget and paste the key from `vigil/widget_key.txt`.

## Put it in Fiori (with your SAP Basis and IT teams, sandbox first)
1. Host the widget at an HTTPS address, on a machine that can read `vigil/vigil.db`:
   `python -m uvicorn vigil.widget:app --host 0.0.0.0 --port 443 --ssl-certfile cert.pem --ssl-keyfile key.pem`
   Keep port 8000 (the main app) private.
2. In `.env`, set `WIDGET_FRAME_ORIGINS=https://your-fiori-host` and, optionally, `WIDGET_KEY`. Restart.
3. In SAP, add a launchpad tile that opens `https://your-widget-host/widget` as a URL application.
   The tool depends on your edition (for example the launchpad designer on premise, or Custom Tiles in Cloud).
4. If SAP blocks the frame, have the admin add the widget host to the trusted sites / content security policy.

## Limits
- One shared key: everyone who has it sees all sources. Use single sign-on before real payroll or financial data.
- Read-only. Reviews are still saved in the main app under Policy audits.
- This is a tile that opens the widget, not a live card on the Fiori home page.
