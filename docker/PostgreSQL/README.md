# PostgreSQL Docker Environment

## Create local secrets

Copy `.env.example` to `.env`, then replace every `replace-with-a-long-random-password` value.

## Start

Run:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\install.ps1
```

PostgreSQL: `localhost:5432`

pgAdmin: `http://localhost:5050`
