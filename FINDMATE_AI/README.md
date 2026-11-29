# FINDMATE AI — College Lost & Found SaaS

A responsive Flask application with Student and Admin portals, student approval, lost/found reports, photo uploads, AI-assisted matching, conversational report drafting, claims, recovery tracking, notifications, analytics and agent audit logs.

## Run on Windows
1. Install Python 3.10+.
2. Extract this ZIP and open the folder in VS Code.
3. In the terminal:

```powershell
python -m venv .venv
.venv\\Scripts\\activate
pip install -r requirements.txt
copy .env.example .env
python app.py
```

4. Visit http://127.0.0.1:5000

## Initial admin login
- Email: `admin@findmate.local`
- Password: `Admin@12345`

Change this password immediately after first login. Replace SECRET_KEY in `.env` before deployment.

## Student registration
Students can self-register using name, register number, date of birth, college email and password. Admin approval is required before login. Admins can also create student accounts directly.

This starter validates uniqueness of register number/email but is not connected to your college ERP. Add an authorized student-registry integration before real deployment.

## AI agent
The app has a controlled AI assistant and a transparent weighted matching engine:
- Understands natural-language lost/found descriptions.
- Extracts a draft report and asks the student to confirm before publishing.
- Ranks candidate lost/found pairs using category, name, description, colour, location and date.
- Rechecks open reports whenever a new report is submitted.
- Alerts both report owners about possible matches.
- Supports claim submission and admin review.
- Logs agent actions for audit.

Optional local LLM: install Ollama, run `ollama pull llama3.2:3b`, keep Ollama running, and set OLLAMA_MODEL in `.env`. Without Ollama, deterministic fallback extraction and matching still work.

Image upload is supported for human review. This version does not claim to perform trained visual identity matching; that can be added using image embeddings later.

## Production checklist
Before a real campus launch, use PostgreSQL, HTTPS, secure secret management, CSRF protection, email/OTP integration, file scanning, backups, privacy/retention rules, rate limiting, monitoring and a security review. Configure actual college identity verification. The included app is a runnable project starter, not a certified production deployment.

## Main modules
- Student portal: dashboard, lost/found reporting, browse/search/filter, AI matches, assistant, notifications, claims and recovery status.
- Admin portal: dashboard analytics, student approval/account management, claims review, agent activity and CSV export.
- Charts: live database counts, monthly lost/found activity and item categories.
