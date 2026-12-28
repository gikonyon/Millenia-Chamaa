# Millenia Group Ventures

1. Google Cloud: create a project, enable billing and the **Cloud SQL Admin API**.
2. Create a PostgreSQL instance (public IP, no authorised networks), a database `chama` and a user `chama_app`. Turn on automated backups.
3. In Cloud SQL Studio, run `schema.sql` as `chama_app`.
4. Create a service account with only the **Cloud SQL Client** role and download its JSON key. Do not commit it.
5. APIs & Services > Credentials: create an OAuth client (Web). Redirect URI: `https://YOUR-APP.streamlit.app/oauth2callback`. Add users on the consent screen if it is in testing.
6. Push this folder to a **private** GitHub repository.
7. share.streamlit.io: new app, pick the repo and `app.py`, paste your secrets (see `.streamlit/secrets.example.toml`).
