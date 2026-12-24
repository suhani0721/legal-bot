# ⚖️ Nyaya Sahayak — Telegram Legal Research Bot

A free Telegram bot for advocates. It answers questions **from Indian law books**, shows the exact sections it used, understands **text, voice notes, PDFs, Word files and photos** in **13 Indian languages + English**, and replies in the same language as **text, Word, PDF, flowchart picture, book-page picture or voice note**.

Everything runs on **free** services: Telegram, Groq, Google Gemini, Supabase, Render, UptimeRobot and (optionally) Vercel.

> This guide assumes you have **never done this before**. Follow the parts in order. Each part says what you will see when it works. Total time: about 2–3 hours the first time.

---

## Contents

0. [How it works (2-minute read)](#part-0--how-it-works)
1. [Set up the project on your Mac](#part-1--set-up-the-project-on-your-mac)
2. [Get the free keys](#part-2--get-the-free-keys)
3. [Create the database (Supabase)](#part-3--create-the-database-supabase)
4. [Put your keys in the `.env` file](#part-4--put-your-keys-in-the-env-file)
5. [Download the law books](#part-5--download-the-law-books)
6. [Load the books into the database](#part-6--load-the-books-into-the-database)
7. [Run the bot on your laptop and test it](#part-7--run-the-bot-on-your-laptop)
8. [Put the code on GitHub (private)](#part-8--put-the-code-on-github)
9. [Deploy on Render so everyone can use it](#part-9--deploy-on-render)
10. [Keep it awake with UptimeRobot](#part-10--keep-it-awake-with-uptimerobot)
11. [Optional: a website on Vercel](#part-11--optional-a-website-on-vercel)
12. [Share it with advocates](#part-12--share-it-with-advocates)
13. [Everyday tasks (update code, add books, see feedback)](#part-13--everyday-tasks)
14. [Free limits — what to expect](#free-limits--what-to-expect)
15. [Troubleshooting](#troubleshooting)

---

## Part 0 — How it works

```
Advocate on Telegram
   │  text / voice note / PDF / Word / photo
   ▼
Our bot (Python, running on Render)
   1. Understand the input
        voice  → Groq Whisper → text + language
        photo / scanned PDF → Groq vision model → text
        PDF / Word → text
   2. Detect the language (Hindi, Tamil, Hinglish, ...)
   3. Decide where to look:
        not a legal question (hi, thanks, everyday questions) → 💬 short general answer
        legal question → the law books first: exact sections named ("IPC 302", "धारा 103")
                         + search by meaning + search by words, in Supabase
        case law / recent changes / an Act not loaded / books have nothing
                       → 🌐 search trusted legal websites (Groq's free browser search;
                         or Tavily), official sites first
   4. Groq AI writes the answer ONLY from those sources, with [1] [2] citations,
      in the advocate's language
   5. Fact-checker (plain code): quotes, case names, citations and links must really
      be in the sources - anything else is marked ⚠️ or removed
   6. Reply: label (📚 / 🌐 / 💬) + text + sources with links
      + buttons → Word · PDF · Voice · Flowchart · Book page · 👍/👎
```

**What each folder/file is:**

| File / folder | What it does |
|---|---|
| `bot/main.py` | Starts the bot (laptop mode or Render mode) |
| `bot/telegram_handlers.py` | Everything users see: commands, messages, buttons |
| `bot/webchat.py` | The web chat: the same assistant in a browser, at `/chat` |
| `bot/static/` | The web chat's page, design, icon and the picture WhatsApp shows for the link |
| `bot/brain.py` | The answering logic and the instructions given to the AI |
| `bot/ai.py` | Talks to Groq and Gemini (answers, voice-to-text, photo reading, search vectors) |
| `bot/web.py` | Searches trusted legal websites when the books don't cover a question |
| `bot/checker.py` | Fact-checker: marks quotes, cases and citations that are not in the sources |
| `bot/library.py` | Talks to the Supabase database (search, users, daily limits, feedback) |
| `bot/languages.py` | Language detection, voices and fonts for 14 languages |
| `bot/files_in.py` | Reads PDFs, Word files and photos sent by users |
| `bot/files_out.py` | Makes Word, PDF, flowchart, book-page picture and voice replies |
| `bot/book_parser.py` | Splits a Bare Act PDF into sections |
| `scripts/ingest.py` | Loads your law books into the database |
| `scripts/check_setup.py` | Checks that all your keys work |
| `scripts/ask.py` | Ask a question from the Terminal (testing without Telegram) |
| `books/` | Put the law book PDFs here. `catalog.json` describes them |
| `fonts/` | Free Noto fonts so PDFs show Hindi, Tamil, Urdu, etc. correctly |
| `landing/` | Optional one-page website (for Vercel) |
| `supabase_setup.sql` | Creates the database tables (you paste it into Supabase once) |
| `supabase_web_search.sql` | Adds the web-search memory table (for databases set up before web search existed) |
| `Dockerfile` | Recipe Render uses to run the bot |
| `.env.example` | Template for your secret keys |

---

## Part 1 — Set up the project on your Mac

**1.1 Open Terminal.** Press `Cmd + Space`, type `Terminal`, press Enter. A window with a text prompt opens. You type commands there and press Enter after each.

**1.2 Check Python.** Type:

```bash
python3 --version
```

You should see `Python 3.11.x` (or 3.12). If you see "command not found", install Python 3.11 from [python.org/downloads](https://www.python.org/downloads/) (click the macOS installer, open it, click Continue until done), then close and reopen Terminal.

**1.3 Go into the project folder.**

```bash
cd ~/e1/legal-bot
```

**1.4 Create a "virtual environment"** (a private box for this project's libraries, so they don't mix with other projects):

```bash
python3 -m venv .venv
```

**1.5 Switch it on:**

```bash
source .venv/bin/activate
```

You will now see `(.venv)` at the start of the Terminal line.
⚠️ **Every time you open a new Terminal window**, run the `cd ~/e1/legal-bot` and `source .venv/bin/activate` commands again.

**1.6 Install the libraries** (takes 2–5 minutes):

```bash
pip install -r requirements.txt
```

✅ Works when it ends with `Successfully installed ...` and no red `ERROR` lines.

---

## Part 2 — Get the free keys

You need 4 things. Keep a notes file open and paste each one there for now.

### 2.1 Telegram bot token

1. Open Telegram on your phone or computer.
2. In the search bar type **@BotFather** and open the one with the blue tick ✔️.
3. Press **Start**, then send: `/newbot`
4. It asks for a **name** → send e.g. `Nyaya Sahayak`
5. It asks for a **username** (must end in `bot`) → send e.g. `nyaya_sahayak_legal_bot`. If it is taken, try another.
6. BotFather replies with a **token** like `7123456789:AAH4k...`. Copy it → this is your `TELEGRAM_BOT_TOKEN`.
7. (Optional) Send `/setdescription` and `/setuserpic` to BotFather to add a description and a picture.

### 2.2 Groq API key (the AI that writes answers and hears voice)

1. Go to [console.groq.com](https://console.groq.com) → **Sign up** (you can use your Google account).
2. In the left menu click **API Keys** → **Create API Key** → give it a name like `legal-bot` → **Submit**.
3. Copy the key (starts with `gsk_`). It is shown **only once**. This is your `GROQ_API_KEY`.

### 2.3 Gemini API key (search by meaning + backup AI)

1. Go to [aistudio.google.com](https://aistudio.google.com) and sign in with Google.
2. Click **Get API key** → **Create API key** → choose or create a project.
3. Copy the key (starts with `AIza`). This is your `GEMINI_API_KEY`.

### 2.4 Your own Telegram user id (to be the admin)

In Telegram, search **@userinfobot**, press Start. It replies with your **Id** (a number like `123456789`). This goes in `ADMIN_TELEGRAM_IDS`. Admins have no daily limit and can use `/stats`.

---

## Part 3 — Create the database (Supabase)

1. Go to [supabase.com](https://supabase.com) → **Start your project** → sign in with GitHub (create a free GitHub account at [github.com](https://github.com) if you don't have one — you need it in Part 8 anyway).
2. Click **New project**:
   - **Name:** `legal-bot`
   - **Database password:** click *Generate*, then copy and save it somewhere safe
   - **Region:** *South Asia (Mumbai)*
   - Click **Create new project** and wait ~2 minutes.
3. **Create the tables:** in the left menu click **SQL Editor** → **New query**.
   - On your Mac, open the file `legal-bot/supabase_setup.sql` (right-click → Open With → TextEdit), press `Cmd + A`, `Cmd + C`.
   - Paste it into the Supabase editor (`Cmd + V`) and click **Run**.
   - ✅ You should see `Success. No rows returned`.
4. **Copy the URL and the secret key:**
   - Click the ⚙️ **Project Settings** (bottom of the left menu).
   - **Data API** → copy the **Project URL** (`https://xxxxxxxx.supabase.co`) → this is `SUPABASE_URL`.
   - **API Keys** → under **Secret keys** click the eye/copy icon on the key starting `sb_secret_...` → this is `SUPABASE_SERVICE_KEY`.
     (If your project only shows **Legacy API keys**, copy the `service_role` key instead.)
   - ⚠️ Never use the *publishable* / *anon* key here, and never share the secret key.

---

## Part 4 — Put your keys in the `.env` file

1. In Terminal (inside `legal-bot`, with `(.venv)` showing):

```bash
cp .env.example .env
```

```bash
open -e .env
```

2. TextEdit opens. Paste each key right after the `=` sign — **no spaces, no quotes**. Example:

```
TELEGRAM_BOT_TOKEN=7123456789:AAH4kExampleExample
GROQ_API_KEY=gsk_exampleexample
GEMINI_API_KEY=AIzaSyExampleExample
SUPABASE_URL=https://abcdefghijk.supabase.co
SUPABASE_SERVICE_KEY=sb_secret_exampleexample
ADMIN_TELEGRAM_IDS=123456789
```

3. Save (`Cmd + S`) and close TextEdit.
4. **Check everything:**

```bash
python scripts/check_setup.py
```

✅ You should see green ticks for Telegram, Groq, Gemini and Supabase. A warning that *the library is empty* is normal — we fill it in Part 6.
❌ If something is red, the line below it (👉) tells you what to fix.

> 🔒 `.env` holds your secrets. It is listed in `.gitignore`, so it is never uploaded to GitHub. Never send it to anyone.

---

## Part 5 — Download the law books

The bot only knows what is in the PDFs you give it. Official Bare Acts are free on **India Code**.

1. Go to [indiacode.nic.in](https://www.indiacode.nic.in).
2. In the search box type the Act name, e.g. `Bharatiya Nyaya Sanhita`, and search.
3. Open the Act → click the **PDF** of the English text → download it.
4. **Rename** the file exactly as in the table below and move it into the `legal-bot/books/` folder (in Finder: Go → Home → e1 → legal-bot → books).

| Save as | Act |
|---|---|
| `BNS.pdf` | Bharatiya Nyaya Sanhita, 2023 |
| `BNSS.pdf` | Bharatiya Nagarik Suraksha Sanhita, 2023 |
| `BSA.pdf` | Bharatiya Sakshya Adhiniyam, 2023 |
| `IPC.pdf` | Indian Penal Code, 1860 |
| `CrPC.pdf` | Code of Criminal Procedure, 1973 |
| `IEA.pdf` | Indian Evidence Act, 1872 |
| `CPC.pdf` | Code of Civil Procedure, 1908 |
| `Constitution.pdf` | Constitution of India (also on [legislative.gov.in](https://legislative.gov.in)) |

💡 **Start with just 2–3 books** (e.g. BNS, BNSS, BSA) to test. Add the rest later.

💡 **Old-to-new section questions** ("IPC 420 ka naya section?"): load both the old and new Acts. If you find an **official IPC→BNS / CrPC→BNSS comparison table** PDF from a government source, add it too (e.g. `IPC_BNS_Table.pdf`) — it makes these answers much better.

**Adding any other book:** put the PDF in `books/` and add an entry to `books/catalog.json` (copy an existing entry and change the file name, title and short code). Books that are not Bare Acts (commentaries, judgments) are cut page by page automatically.

⚠️ **Copyright:** Bare Acts are free to use. Only add commentaries or other publishers' books if you have permission.

---

## Part 6 — Load the books into the database

**6.1 Preview first** (free, uses no AI):

```bash
python scripts/ingest.py --check
```

For each book it prints how many sections it found, and saves a preview file like `books/_preview_BNS.txt`. Open one: you should see section numbers going up in order with their headings (`page 34 | Section 103 | Punishment for murder`). If a book shows only `Page` rows, it still works — answers will cite page numbers instead of sections.

**6.2 Load for real:**

```bash
python scripts/ingest.py
```

It creates "embeddings" (the meaning of each section as numbers) using Gemini, then stores everything in Supabase. Each book takes a few minutes. ✅ You will see `✅ stored N pieces` for each book.

Progress is saved after every batch. If it stops with `⏸ Stopped: Gemini daily free limit reached`, nothing is lost: run the same command again after the limit resets (around 1:30 PM India time) and it continues where it stopped. Finished books are skipped automatically.

**6.3 Test an answer from the Terminal:**

```bash
python scripts/ask.py "What is the punishment for murder under BNS?"
```

You should get an answer with `[1]` citations and a `📚` sources line.

---

## Part 7 — Run the bot on your laptop

```bash
python -m bot.main
```

✅ You will see `Starting in POLLING mode (laptop)`.

Now open Telegram, search for your bot's username, press **Start**, and try:

- ✍️ `What is the punishment for murder under BNS?`
- ✍️ `IPC 420 ka naya section kya hai?` (Hinglish)
- ✍️ `धारा 498A में जमानत कैसे मिलती है?`
- 🎤 Hold the microphone button and ask a question in Hindi/Tamil/any language
- 📄 Send a PDF (e.g. a legal notice) — with or without a question as the caption
- 📷 Send a photo of a printed document
- Tap the buttons under an answer: **📄 Word**, **📕 PDF**, **🔊 Voice**, **🔀 Flowchart**, **📖 Book page**
- Send `/language` and choose a language
- Send `Explain article 21, send as PDF` — the PDF comes automatically

To stop the bot press `Ctrl + C` in Terminal. The bot only works while your laptop runs it — that is why we deploy it next.

---

## Part 8 — Put the code on GitHub

Render takes the code from GitHub, so we upload it there (as a **private** repository).

**8.1 Log in to GitHub from Terminal** (one time). You already have Homebrew, so:

```bash
brew install gh
```

```bash
gh auth login
```

Choose: **GitHub.com** → **HTTPS** → **Yes** (authenticate Git) → **Login with a web browser**. Copy the 8-character code shown, press Enter, paste the code in the browser page, and approve.

**8.2 Tell Git your name and email** (one time; use the email of your GitHub account):

```bash
git config --global user.name "Your Name"
```

```bash
git config --global user.email "you@example.com"
```

**8.3 Create the private repository and upload** (run these one by one, inside `legal-bot`):

```bash
git init
```

```bash
git add .
```

```bash
git commit -m "First version of the legal bot"
```

```bash
git branch -M main
```

```bash
gh repo create legal-bot --private --source=. --push
```

✅ Open [github.com](https://github.com) → your `legal-bot` repository. You should see the folders. **Check that there is no `.env` file in the list** (it must stay secret).

> Why private? The repo contains your book PDFs (needed for the 📖 Book page button). Keep it private.

---

## Part 9 — Deploy on Render

1. Go to [render.com](https://render.com) → **Get Started** → sign up **with GitHub**.
2. Click **+ New** → **Web Service**.
3. Under *Git Provider* choose **GitHub**. If `legal-bot` is not listed, click **Configure account** and give Render access to the `legal-bot` repository. Select it → **Connect**.
4. Fill in:
   - **Name:** `legal-bot` (your address becomes `https://legal-bot-xxxx.onrender.com`)
   - **Language / Runtime:** **Docker** (Render picks this up from the `Dockerfile`)
   - **Branch:** `main`
   - **Region:** **Singapore** (closest to India)
   - **Instance Type:** **Free**
5. **Environment Variables:** click **Add from .env**, open your `.env` file (`open -e .env`), copy everything, paste it into the box, and click **Add variables**. (Or add them one by one: name on the left, value on the right.)
6. Open **Advanced** → **Health Check Path** → type `/health`.
7. Click **Deploy Web Service**. The first build takes 3–8 minutes. Watch the **Logs**.
8. ✅ It works when the logs show `Webhook set to https://legal-bot-xxxx.onrender.com/telegram`.
9. Test the bot again in Telegram — it now runs on Render, even with your laptop closed.

⚠️ **Don't run `python -m bot.main` on your laptop while Render is running the bot.** Laptop mode switches Telegram away from Render. If you did, go to Render → your service → **Manual Deploy** → **Restart service** to switch it back.

---

## Part 10 — Keep it awake with UptimeRobot

Free Render services **sleep after 15 minutes** without visits, and then take about a minute to wake up. A free "pinger" visits every 5 minutes so it never sleeps (this also keeps your Supabase project from pausing).

1. Go to [uptimerobot.com](https://uptimerobot.com) → **Register for FREE** → confirm your email.
2. Click **+ New monitor** (or *Add New Monitor*).
3. **Monitor type:** HTTP(s). **URL:** `https://legal-bot-xxxx.onrender.com/health` (your Render address + `/health`). **Interval:** 5 minutes.
4. Click **Create monitor**. ✅ It turns green ("Up").

> Render gives 750 free hours per month. One always-on service uses about 744, so **run only this one free service** on your Render account.

---

## Part 11 — Optional: a website on Vercel

A simple page with an **Open in Telegram** button, easy to share in WhatsApp groups.

1. Open `landing/index.html` in TextEdit and replace `YOUR_BOT_USERNAME` with your bot's username (without `@`). Save.
2. Upload the change:

```bash
git add . && git commit -m "Set bot username on website" && git push
```

3. Go to [vercel.com](https://vercel.com) → **Sign Up** with GitHub.
4. **Add New…** → **Project** → find `legal-bot` → **Import**.
5. **Root Directory:** click **Edit** → choose `landing` → **Continue**. **Framework Preset:** *Other*.
6. Click **Deploy**. ✅ You get an address like `https://legal-bot-xxxx.vercel.app`.

---

## Part 12 — Share it with advocates

- Share the bot link: `https://t.me/your_bot_username` (or your Vercel page).
- **Only for advocates?** Set an access code: Render → your service → **Environment** → add `ACCESS_CODE` = e.g. `NYAYA2027` → **Save** (it restarts). New users must send `/code NYAYA2027` once.
  Even easier, share this link — it enters the code automatically: `https://t.me/your_bot_username?start=NYAYA2027`
- Change the daily limit with `DAILY_QUESTION_LIMIT` (default 20 questions per person per day).

---

## Part 13 — Everyday tasks

**Change the code and redeploy:** after editing files, run:

```bash
git add . && git commit -m "Describe your change" && git push
```

Render rebuilds and restarts the bot by itself (watch the Logs).

**Add or update a book:** put the PDF in `books/`, add it to `books/catalog.json`, then:

```bash
python scripts/ingest.py
```

(use `python scripts/ingest.py --force BNS.pdf` to reload a changed book), then `git add . && git commit -m "Add book" && git push` so the 📖 Book page button can show it.

**See how it is used:** send `/stats` to the bot (admins only).

**Read feedback (👍/👎):** Supabase → **Table Editor** → `feedback`.

**If a model disappears** (free AI models change often): run `python scripts/check_setup.py` on your laptop. It tells you which model names no longer exist. Pick current ones from [console.groq.com/docs/models](https://console.groq.com/docs/models), put them in `.env` **and** in Render → Environment.

---

## Part 14 — Web search: case law, recent changes, more Acts

When the law books don't cover a question, the bot searches trusted legal websites and answers only from the pages it found, with links. It goes to the web when the question:

- names a case (*"Arnesh Kumar v. State of Bihar"*) or asks for judgments / case law;
- asks for something recent (*"latest amendment"*, *"notification 2026"*);
- is about an Act that is not loaded yet (e.g. *"NI Act 138"* while only BNS is loaded);
- or the books simply have nothing on it.

Official sites (`*.gov.in`, `*.nic.in`: Supreme Court, India Code, High Courts, e-Gazette) come first, then Indian Kanoon (full text), then legal news (LiveLaw, Bar & Bench) marked **📰 secondary**. Every answer starts with where it came from (📚 / 🌐 / 💬), and the fact-checker marks with ⚠️ any quote, case name or citation it could not find in the sources.

**14.1 Create the web-search memory table** (one time, 1 minute): Supabase → **SQL Editor** → **New query** → paste the whole of `supabase_web_search.sql` → **Run**. (Without it the bot still works; it just searches again every time.)

**14.2 Recommended: add Tavily search** (free, 1,000 searches a month, no card). A Groq web search reads whole pages (about 15,000 words-pieces), which uses up Groq's free daily allowance fast; with a Tavily key the bot searches with Tavily first and keeps Groq for writing answers:
1. Go to [tavily.com](https://tavily.com) → **Sign up** → copy your API key (starts with `tvly-`).
2. Put it in `.env` as `TAVILY_API_KEY=tvly-...` **and** in Render → your service → **Environment** → add `TAVILY_API_KEY`.

Without a Tavily key, web search still works with Groq's built-in browser search (it uses your Groq key), just with fewer answers per day.

**14.3 Turn web search off** (books only): set `WEB_SEARCH=no` in `.env` and on Render.

**14.4 Add more Acts** (the more that is in the books, the less the bot needs the web, and book answers are the most reliable). Download each Bare Act PDF from [indiacode.nic.in](https://www.indiacode.nic.in) (search the Act's name → open it → download the PDF), save it in `books/` with **exactly** this file name, then run `python scripts/ingest.py`. They are already described in `books/catalog.json`:

| Save as | Act |
|---|---|
| `IPC.pdf` · `CrPC.pdf` · `IEA.pdf` | Old codes, still used in cases from before 1 July 2024 |
| `Constitution.pdf` · `CPC.pdf` | Constitution of India · Code of Civil Procedure |
| `NI_Act.pdf` | Negotiable Instruments Act (cheque bounce, s.138) |
| `Contract_Act.pdf` · `TP_Act.pdf` · `SR_Act.pdf` · `Limitation_Act.pdf` | Contract · Transfer of Property · Specific Relief · Limitation |
| `HMA.pdf` · `HSA.pdf` · `DV_Act.pdf` · `Dowry_Act.pdf` | Hindu Marriage · Hindu Succession · Domestic Violence · Dowry Prohibition |
| `POCSO.pdf` · `NDPS.pdf` · `SC_ST_Act.pdf` · `JJ_Act.pdf` | POCSO · NDPS · SC/ST (Atrocities) · Juvenile Justice |
| `IT_Act.pdf` · `MV_Act.pdf` · `Consumer_Act.pdf` · `RTI_Act.pdf` · `Arbitration_Act.pdf` | IT · Motor Vehicles · Consumer Protection · RTI · Arbitration |

Gemini's free plan embeds about 1,000 pieces a day, so load 1–2 Acts a day; if the limit stops the loader, just run it again the next day. After loading, `git add books && git commit -m "Add books" && git push` so the 📖 Book page button works for them too.

---

## Part 15 — Web chat, and sharing it on WhatsApp (free)

The same assistant also works in any browser, at your Render address + `/chat`, for example `https://legal-bot-xxxx.onrender.com/chat`. It takes typing, voice, photos, PDF and Word files, and gives the same answers and downloads as Telegram.

**Why not a bot inside WhatsApp?** Meta's rules (section 4.7 of the [WhatsApp Business Platform terms](https://www.facebook.com/legal/Meta-Terms-for-WhatsApp-Business-Platform)) do not allow services whose main job is AI answers, except in [listed countries](https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing/ai-providers). India was not on that list in December 2026. Unofficial "WhatsApp bot" tools can get your number banned. So WhatsApp only shares the link, and the chat runs on your own page.

**15.1 Try it on your laptop** (no Telegram needed): run `.venv/bin/python -m bot.webchat`, then open <http://localhost:8099/chat>.

**15.2 Settings** (`.env` on the laptop, **Environment** on Render; all optional):

| Setting | What it does |
|---|---|
| `WEB_ACCESS_CODE` | Empty = anyone with the link can use it. Set a code, e.g. `NYAYA2027`, and share `https://your-address/chat#code=NYAYA2027`: the link enters the code by itself. If it is empty, `ACCESS_CODE` is used for the web chat too |
| `DAILY_QUESTION_LIMIT` | Questions per person per day (20), the same as on Telegram |
| `WEB_DAILY_TOTAL` | Questions per day for all website visitors together (120), so Telegram users keep some of the free allowance |
| `WEB_CHAT` | `no` turns the web chat off |

**15.3 Move your number to WhatsApp Business** (free, no card). The same number cannot be on both apps; your normal WhatsApp account becomes the business account.
1. Back up first: WhatsApp → **Settings** → **Chats** → **Chat backup** → **Back up**.
2. Install **WhatsApp Business** on the **same phone** and open it.
3. It offers the number you already use: choose it, and allow it to bring over your chats. ([WhatsApp's own steps](https://faq.whatsapp.com/3059780464322392/))
4. Don't delete the old WhatsApp app until you see your chats in WhatsApp Business.
5. Business name: `Nyaya Sahayak`. Skip offers for ads or Meta Verified; those cost money.

**15.4 Add the link** (menu names can differ a little between phones):
1. **Business profile** → website → your `/chat` link. In the description say it is a free AI research assistant, not a law firm.
2. **Business tools** → **Greeting message** → turn it on, and paste:
   ```
   Namaste! This is Nyaya Sahayak, a free AI research assistant for Indian law.

   Ask your question here (type, speak, or send a photo or PDF):
   https://YOUR-ADDRESS.onrender.com/chat

   Prefer Telegram? https://t.me/YOUR_BOT_USERNAME

   This is research help, not legal advice.
   ```
3. Under **Recipients** choose **Everyone not in address book** (iPhone: **Exclude my contacts**), so friends and family don't get this message.
4. **Business tools** → **Quick replies**: save the same text as `/law`, to send it to anyone with one tap.

**Put it on the home screen like an app:** open the link in Chrome → **⋮** → **Add to Home screen** (iPhone: Safari → **Share** → **Add to Home Screen**).

---

## Free limits — what to expect

Free plans change often. These were the published numbers in December 2026:

| Service | Free limit (approx.) | What it means for the bot |
|---|---|---|
| Groq chat models (gpt-oss-120b, qwen, gpt-oss-20b) | ~100 requests/day **each** (check: Groq console → Settings → Limits) | ~250–300 answers per day in total; the bot moves to the next model when one runs out |
| Groq Whisper (voice) | ~100 voice notes/day per model | Two Whisper models → ~200 voice questions/day |
| Groq browser search (web) | Works on the free plan (tested Dec 2026); counts against the same Groq daily limits | One search reads ~15,000 tokens, so without Tavily expect fewer web answers per day; repeated questions come from the 7-day memory |
| Tavily (recommended) | 1,000 searches/month | Searches first when its key is set; Groq's search is the backup |
| Gemini | Embeddings ~1,000 requests/day; Flash answers are only a backup | Plenty for searching; Gemini is never sent users' documents |
| Render | 750 hours/month, 512 MB memory, sleeps after 15 min | Always on with UptimeRobot; one service only |
| Supabase | 500 MB database, pauses after 7 days without activity | Thousands of book sections fit; the health check keeps it active |

When every model is out of quota the bot politely says *"The free AI service is busy…"*. If many advocates use it, a paid Groq plan (pay per use, low cost) removes most limits — just change the key.

**Web chat privacy:** the web chat recognises a visitor by a random number in a cookie. It does not know names or phone numbers. The conversation stays in the visitor's browser tab; the bot saves a question and answer only when someone taps 👍 or 👎.

**Privacy:** typed questions go to Groq (answers and web search, through Groq's search partner) and Google (search by meaning). For uploaded documents, web search is sent only short topic keywords with no names or personal details. Uploaded documents and photos go only to Groq, are kept in memory for 30 minutes, and are never saved by the bot. Tell your users this — the `/start` message already does.

---

## Troubleshooting

| Problem | What to do |
|---|---|
| `command not found: python` | Use `python3`, or switch on the environment: `source .venv/bin/activate` |
| `(.venv)` not shown | Run `cd ~/e1/legal-bot` then `source .venv/bin/activate` |
| `ModuleNotFoundError` | Environment not active, or run `pip install -r requirements.txt` again |
| `check_setup.py` says a model doesn't exist | Update the model names in `.env` (and on Render) — see Part 13 |
| Bot doesn't reply after deploying | Render → Logs. Check all environment variables are set. Make sure the bot isn't also running on your laptop. Click **Restart service** |
| "The free AI service is busy" | Daily free limit reached. Wait (limits reset daily), or lower `DAILY_QUESTION_LIMIT` |
| `ingest.py` shows 429 / RESOURCE_EXHAUSTED | Free per-minute limit. Wait 2 minutes and run it again |
| Answers say "the loaded books do not cover it" | The book is missing or wasn't loaded. Check `python scripts/check_setup.py` (library count) and the preview files |
| "I could not find this… searching legal websites did not work" | The free searches were busy or used up for today. Try again in a few minutes, or add a Tavily key (Part 14.2) |
| Web chat says "Waking up the server" | Render's free server was asleep. Set up UptimeRobot (Part 10) |
| Web chat can't record voice | The page needs microphone permission, and must be opened in Chrome or Safari, not inside another app |
| Many ⚠️ marks in an answer | The AI wrote something the sources don't say word-for-word. Check those parts yourself; 👎 the answer so you can review it later |
| Hindi voice note comes out in Urdu letters | Send `/language` and choose हिन्दी — the bot then tells the speech engine the language |
| No 🔊 voice for Punjabi, Odia, Assamese | No free voice exists for these yet; text, Word and PDF still work |
| No 📖 Book page button | The PDF isn't on the server: make sure the book is in `books/` and pushed to GitHub |
| Render build failed | Open the Logs, read the last red lines. Usually fixed by pushing a corrected file |
| You shared a key by mistake | Delete it and create a new one (BotFather `/revoke`, Groq, Gemini, Supabase), then update `.env` and Render |

---

⚠️ **Disclaimer:** this bot is an AI research assistant. It can make mistakes. It is not a lawyer and its answers are not legal advice. Advocates must verify every answer against the official text before relying on it.
