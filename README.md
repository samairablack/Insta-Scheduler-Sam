# Instagram Story Scheduler

Schedule Instagram stories from a web dashboard. GitHub Actions posts them for you,
for free, even when your computer is off.

```
 You (phone or laptop)            GitHub (free)                          Instagram
┌──────────────────────┐  upload  ┌──────────────────────────────┐  API  ┌──────────┐
│ Dashboard            │────────▶ │ repo: media/ + schedule.csv  │─────▶ │  Story   │
│ (GitHub Pages site)  │          │ Action runs every ~5 minutes │       │  posted  │
└──────────────────────┘ ◀────────│ writes results to status.json│       └──────────┘
                          status  └──────────────────────────────┘
```

* **Dashboard** (`index.html`): drop in images/videos, pick times (or "every 3 hours
  starting Monday 9am"), see what's scheduled, posted or failed. Images are converted to
  1080×1920 JPEGs automatically, with an optional blurred fill for photos that aren't 9:16.
* **Poster** (`scripts/post_stories.py` + `.github/workflows/post-stories.yml`): every
  5 minutes it publishes whatever is due using Instagram's official Content Publishing
  API. It never double-posts, retries failures up to 3 times, and skips stories that are
  more than 12 hours late.
* **Auto stories for Arsenal** (`scripts/auto_stories.py`): your own templates, filled
  with live data and posted automatically: an opponent preview with both clubs' logos the
  day before, a matchday preview 3 hours before kick-off,
  the half-time score, the full-time result, and every new Arsenal headline. See
  [Auto stories](#auto-stories-arsenal). After league matches it also posts the updated league table.
  The men's and women's teams each have their own set of templates.
* **Weekly feed post** (`scripts/feed_posts.py`): every Monday at 9:00 AM UK time, a
  "Fixtures this week" carousel on your feed, with a men's and a women's slide. See
  [Feed posts](#feed-posts-fixtures-this-week).
* **Insights & experiments** (`scripts/insights.py`): saves every story's numbers before
  Instagram deletes them, reads feed posts and Reels at 1, 3, 7 and 28 days, counts
  followers daily, runs A/B tests on designs and preview timing, and writes a
  weekly summary with Claude. Recommendations appear in the dashboard with an **Apply**
  button; nothing changes until you click it. See [Insights](#insights-and-experiments).
* **Token keeper** (`refresh-token.yml`): refreshes your Instagram token weekly so it
  doesn't expire after 60 days.

Setup takes about 20 minutes, once.

---

## Before you start

* **Your Instagram account must be a Business account.** Instagram only allows
  stories to be published through its API from Business accounts. Creator accounts
  can post feed photos and reels through the API, but not stories. To switch (free,
  reversible), open the Instagram app and go to **Settings → Account type and tools →
  Switch to business account**.
* A free **GitHub** account.
* A free **Meta for Developers** account: log in at
  [developers.facebook.com](https://developers.facebook.com) with your Facebook account.

---

## Setup

### 1. Put these files in a new GitHub repository

1. On GitHub, click **New repository**. Name it, e.g. `story-scheduler`, and make it
   **Public**. (On the free plan, GitHub Pages needs a public repo, and Instagram has to
   be able to download your media from a public link. See [Privacy](#privacy).)
2. Upload **all** the files from this folder, including the hidden `.github` folder and
   `.nojekyll`. The easiest ways:
   * **GitHub Desktop**: clone the empty repo, copy the files in, then commit and push.
   * **Command line**, from inside this folder:
     ```bash
     git init -b main
     git add -A
     git commit -m "Story scheduler"
     git remote add origin https://github.com/YOUR-USERNAME/story-scheduler.git
     git push -u origin main
     ```
   * Uploading through the website works too, but Finder and Explorer hide dot-folders.
     Afterwards, check that `.github/workflows/` appears in the repo.

### 2. Turn on GitHub Pages

Go to **Settings → Pages**. Under *Build and deployment*, choose **Deploy from a branch**,
branch **main**, folder **/ (root)**, then **Save**. After a minute your dashboard is at:

```
https://YOUR-USERNAME.github.io/story-scheduler/
```

Instagram downloads your media from this same site.

### 3. Get an Instagram access token

Meta now sets up new apps with **Unified Login**. Older apps may still offer
"Instagram login" instead; see the note at the end of this step. The scheduler works
with either kind of token and detects which one you've given it.

**You need a business portfolio** (free, no verification) at
[business.facebook.com](https://business.facebook.com). Your app must belong to it, and
so must your Instagram account. To add the Instagram account: in Business settings, go
to **Accounts → Instagram accounts → Add** and log in to Instagram. If the *API setup
with Unified login* option doesn't appear in your app, this is usually why.

1. Go to [developers.facebook.com/apps](https://developers.facebook.com/apps) and choose
   **Create app**. Pick the use case **Manage messaging & content on Instagram**, and
   connect your business portfolio when asked. Any app name will do.
2. Open **Use cases → Customize** (on the Instagram use case) → **API setup with
   Unified login**.
3. Under **1. Configure your app**, click **Create new configuration**. Make sure it
   includes `instagram_basic`, `instagram_content_publish` and `instagram_manage_insights`.
   You can remove the ads permissions. If you're offered a token setting, choose
   **never expire**. Save, and make sure the configuration is selected.
4. Under **2. Generate access tokens**, click **Add account** and add your Instagram
   username as an **Instagram Tester**.
5. Accept the invite on **instagram.com in a web browser**, not the app: go to
   *Settings → Website permissions → Apps and websites → Tester invites*.
6. Back in the dashboard, refresh the page and click **Generate token** next to your
   account. Log in, pick your business portfolio and Instagram account, and finish.
   **Copy the token straight away**, because Meta only shows it once.

You're posting to your own account, so the app can stay **unpublished** (development
mode); App Review is only for apps that other people log into.

> **Older apps with "API setup with Instagram login":** add your account under
> *Generate access tokens*, approve `instagram_business_basic`,
> `instagram_business_content_publish` and `instagram_business_manage_insights`, and
> generate a token (it starts with `IG`). These last 60 days; the weekly job renews them
> (see step 7).

### 4. Add the token to GitHub

In your repo, open **Settings → Secrets and variables → Actions**.

**Secrets** tab → **New repository secret**:

| Name | Value |
|---|---|
| `IG_ACCESS_TOKEN` | the token from step 3 |

**Variables** tab (optional):

| Name | Default | What it does |
|---|---|---|
| `TIMEZONE` | `America/Toronto` | Time zone for times you type into `schedule.csv` by hand without an offset. The dashboard always saves an exact offset. |
| `LATE_LIMIT_HOURS` | `12` | Stories more than this many hours overdue are skipped instead of posted. |
| `MEDIA_BASE_URL` | your Pages URL | Only set this if your media is hosted somewhere else. |
| `IG_ACCOUNT` | (first account) | Your Instagram username, only needed if your token covers more than one account. |

### 5. Test it

Open the **Actions** tab. If GitHub asks, click **I understand my workflows, enable
them**. Then choose **Check setup → Run workflow**. In the log you should see:

```
✅ Connected to @yourname (id …), account type: BUSINESS
✅ Publishing quota: …
```

### 6. Connect the dashboard

1. Create a GitHub token for the dashboard: **GitHub → Settings → Developer settings →
   Personal access tokens → Fine-grained tokens → Generate new token**.
   * *Repository access*: **Only select repositories** → your scheduler repo
   * *Permissions → Repository permissions*:
     * **Contents: Read and write** (required)
     * **Actions: Read and write** (optional; enables the **Check now** and **Run analysis now** buttons)
2. Open your dashboard URL, click **⚙ Settings**, paste the token, and click **Save &
   connect**. Owner and repo are filled in for you. The token is saved only in that
   browser. Do this once on each device you use, e.g. your phone and your laptop.

### 7. (Only for "IG…" tokens) Let the token renew itself

With **Unified Login** and a token set to *never expire*, you can skip this step. The
weekly job just checks the token still works and emails you (via GitHub) if it stops.

Instagram Login tokens (starting with `IG`) last 60 days. When Instagram renews a token,
it may issue a new one. To let the weekly job save that
new token automatically, create a second fine-grained token limited to the same repo with
**Secrets: Read and write**, and add it as a repository secret named **`GH_PAT`**.

Without it, the job still keeps the current token alive when Instagram allows that.
If Instagram does issue a new token, the job fails and GitHub emails you, so you can
paste a fresh token into `IG_ACCESS_TOKEN` (step 3).

**You're done.** Drop a test image into the dashboard, schedule it a few minutes from now,
press **Check now**, and watch it appear on your story.

### 8. (Recommended for men's league matches) Get a free football data key

Match stories work without this key: arsenal.com supplies every men's and women's match.
The key adds football-data.org as the main source for men's Premier League and Champions
League matches, and for their league tables (the men's table story needs it).

1. Register at [football-data.org](https://www.football-data.org/client/register). It's
   free, and your API key arrives by email.
2. Add it as a repository secret named **`FOOTBALL_DATA_TOKEN`** (as in step 4).
3. Run **Actions → Check setup** again. The second step should show Arsenal's next
   matches (men's and women's), the women's league position and the latest headline.

Your auto-story templates start **turned off**. Read the next section, then turn them on
from the dashboard.

### 9. (For the weekly AI summary) Add a Claude API key

1. Create an API key in the [Claude Console](https://platform.claude.com).
2. Add it as a repository secret named **`ANTHROPIC_API_KEY`**.

The analysis uses a few short requests a week. Without a key, the Insights page still
works and the weekly summary is written from the statistics alone.

> **Already set up before this version?** Make sure your Instagram token includes the
> insights permission (`instagram_manage_insights`, or `instagram_business_manage_insights`
> for "IG…" tokens). If not, generate a new one (step 3) and paste it into the
> `IG_ACCESS_TOKEN` secret. Otherwise stories still post, but the Insights page stays empty.

---

### 10. (Recommended) Make it run on time

GitHub treats the "every 5 minutes" schedule as best effort: when Actions is busy it
delays runs or skips them altogether, sometimes for hours. Match days are covered by
*match day mode* (see [Club posts](#club-posts-goals-half-time-full-time-line-ups)), but
stories you schedule yourself only go out when a run happens. A free outside timer that
starts the job every 5 minutes fixes this:

1. Make a token for the timer: GitHub → **Settings → Developer settings → Fine-grained
   tokens → Generate new token**. Repository access: **Only select repositories** → this
   repo. Permissions: **Actions: Read and write** (nothing else). Pick the longest
   expiry you're comfortable with and note the date.
2. Create a free account at [cron-job.org](https://cron-job.org) and **Create cronjob**:
   * URL: `https://api.github.com/repos/YOUR-USERNAME/YOUR-REPO/actions/workflows/post-stories.yml/dispatches`
   * Schedule: every 5 minutes
   * **Advanced**: request method **POST**; request body `{"ref":"main"}`; headers
     `Authorization: Bearer YOUR-TOKEN`, `Accept: application/vnd.github+json`,
     `X-GitHub-Api-Version: 2022-11-28`
3. Save, then use **Test run**: it should answer `204`, and a new *Post scheduled stories*
   run appears in the Actions tab.

Runs never overlap (a new one waits for the current one), so the timer and GitHub's own
schedule can both stay on. When the token expires, the timer gets `401`: make a new token
and paste it into the cronjob.

---

## Auto stories (Arsenal)

The **Auto stories** panel on the dashboard has three tabs: **Men's matches**,
**Women's matches** and **News**. The men's and women's tabs have the same templates
each, so the two teams can have different designs; the women's files end in `-women`
(e.g. `templates/fulltime-women.json`). Each tab shows how many of its templates are on.

| Template | Posts | Notes |
|---|---|---|
| Opponent preview | From noon (your `TIMEZONE`) the day before the match | See [Opponent preview](#opponent-preview) |
| Matchday preview | 3 hours before kick-off | Change it, or test another time, on the Insights page |
| Team line-up | When @arsenal / @arsenalwfc posts the team news | See [Club posts](#club-posts-goals-half-time-full-time-line-ups) |
| Goal | When @arsenal / @arsenalwfc posts a goal | See [Club posts](#club-posts-goals-half-time-full-time-line-ups) |
| Half-time score | When @arsenal / @arsenalwfc posts the half-time score | See [Club posts](#club-posts-goals-half-time-full-time-line-ups) |
| Full-time result | When @arsenal / @arsenalwfc posts full-time | If they haven't within 30 minutes of the match ending, it's made from arsenal.com's match data instead |
| News headline | For every new men's or women's article on arsenal.com | Full-screen article photo, headline and summary. Academy, club and foundation articles and photo galleries are skipped. At most 3 per check; articles older than 6 hours are skipped |
| League table | Men: after Premier League and Champions League league-phase matches (needs the football-data.org key). Women: after Women's Super League matches | Shows 5 rows around Arsenal |

**After a match:** the full-time result first. At least 5 minutes later the
league table follows, but only once the table includes the result, so it never shows
the old positions. If the table isn't updated within 12 hours, it's skipped.

Each story posts **once**, automatically, with no approval step. It's retried up to 3
times if Instagram rejects it, and GitHub emails you if it still fails.

### Opponent preview

A video story for each match, men's and women's separately: "ARSENAL VS CRYSTAL PALACE",
both logos, the competition, the date and the kick-off time in your `TIMEZONE`. It goes out
once, between noon and midnight the day before the match. To start earlier or later, add
`"opponent_hour": 9` (0-23) to `settings.json`. Matches with no kick-off time yet are skipped.

**Logos** come from football-data.org (needs its free key), including for women's and cup
matches, where the club is looked up by name. If a logo is missing or looks soft, upload your
own to a `logos/` folder, named after the club: `logos/crystal-palace.png`,
`logos/london-city-lionesses.png`, `logos/arsenal.png` (transparent PNG, 600 px or larger). An
uploaded logo always wins. Without any logo, the club's name is shown in a white circle.
**Actions → Check setup** says which logo each team's next opponent will get. Club logos are
trademarks, so check you're happy with how you use them.

The templates are `templates/opponent.json` and `templates/opponent-women.json`; both use
`templates/opponent-video.mp4` as the background. In the editor, the logos are boxes you can
move and resize like any other.

**Where the match data comes from:**

| Matches | Source |
|---|---|
| Men's Premier League and Champions League | football-data.org (free key, step 8) |
| Men's FA Cup, League Cup and anything else | arsenal.com |
| All women's matches (WSL, Champions League, cups) | arsenal.com |
| Women's league table | arsenal.com |

arsenal.com also takes over the men's league matches when football-data.org is down or
has no key. Each match is tracked once per team per day, so a story never posts twice
even if the source changes mid-match.

arsenal.com's match data isn't an official public service: it's what the website itself
uses, and the club could change it without warning. If it stops working, the bot logs
the reason, skips the stories that need it, and men's league stories carry on from
football-data.org. **Check setup** shows whether it's reachable. As you're affiliated with
the club, it's worth asking Arsenal's digital team for approved access.

Two details about arsenal.com matches. A match with no kick-off time yet ("TBC") gets no
preview until the time is announced. And half-time is detected from the match period
when the data includes it; otherwise the story posts when the first-half score appears,
between 45 and 70 minutes after kick-off. Scores from both sources can be slightly
delayed, which is why there's no "goal alert" story.

**News:** headlines come from the sources in the repository **variable** `NEWS_FEEDS`
(comma-separated). If it isn't set, the bot reads arsenal.com plus the Arsenal feeds of
BBC Sport and The Athletic:

```
https://www.arsenal.com/news,https://feeds.bbci.co.uk/sport/football/teams/arsenal/rss.xml,https://www.nytimes.com/athletic/rss/football/arsenal/
```

(Sky Sports' Arsenal page can't be read by the bot, and the Guardian refuses automated
visits, so they aren't included.)

Only **club updates** become stories: injuries and returns, team news, signings and
departures, contracts, awards, tributes, the manager confirming something, and
announcements. A headline has to be one of those to count, from news sites and arsenal.com
alike, so features, analysis and club content (Bench Cam, Access All Areas, behind the
scenes, Christmas traditions…) are left out. arsenal.com is checked more strictly: only
pages under `arsenal.com/news/` count (not features, long reads, quizzes or ticket
information), and press conference transcripts, player quotes and match reaction are left
out too. Also left out, from every source: galleries, match reports and results, player
ratings, live blogs, videos, previews and predictions, betting, opinion and pundits,
question headlines, quizzes, transfer rumours and gossip, features and reviews, and other
clubs' news (`scripts/news_filter.py`). When
several sites carry the same story, it's posted once. At most `MAX_NEWS_PER_DAY` (8)
headline stories go out a day. **Actions → Check setup** lists, per site, a few headlines
kept (✓) and left out (✗) with the reason.

**Motion headlines (A/B test):** `templates/headline-b.json` is version B of the headline
story: the same design, posted as an 8-second video. The photo slowly zooms in, the
headline slides up and fades in, then the summary and the source ("via BBC Sport") fade
in. While version B is switched on, headline stories alternate between A (photo) and B
(motion), and the weekly insights compare them. In the dashboard's template editor, the
**Motion** switch and its settings (seconds, zoom, text animation) work on any photo story
template. To see one before it goes out, run **Actions → Test an auto story** with
`headline` and version `A` (or `B` while an A/B test is running).

**Photos:** news sites' photos usually belong to agencies such as Getty or PA, which do
chase Instagram reposts. So by default (`NEWS_PHOTOS` = `club`) a news site's story uses
a recent arsenal.com photo of the player it's about, or the template's own background.
`article` uses the site's photo instead (only if you have the rights); `none` always
uses the template background. arsenal.com stories always use their own photo.

A source can be an **RSS feed** or an **ordinary news web page**. For the club's own news,
use:

```
https://www.arsenal.com/news/all/1
```

For arsenal.com news pages, the bot reads the article list the page itself loads from
the club's data service (the page builds that list with JavaScript, so the plain page has
no articles in it). `https://www.arsenal.com/news/women/1` or `/news/men/1` give only that
team's articles. For any other web page, the bot collects the article links on it. Either
way, it opens each new article to read its proper headline and publish time. Separate several sources with
commas. For general football feeds, also set `NEWS_KEYWORD` to `Arsenal`. Whenever a
source is new to the bot (on first use, or after you change `NEWS_FEEDS`), it only
records the articles already there, so you won't get a burst of old headlines.

If *Check setup* says the site **refused the request (HTTP 403)**, the website is blocking
automated visits from GitHub's servers. Ask the club's digital team to allow it, or to
provide a feed.

### Making your own templates

1. Design a **1080 × 1920** background in Canva, Photoshop or similar. Leave empty space
   wherever live text should go, such as the score, team names or headline. Logos,
   stripes, your handle and fixed words can be part of the image. Export as JPG or PNG.
2. In the dashboard, open **Edit template** on one of the cards, then click **Change
   background** and pick your image.
3. Drag the text boxes into place and resize them with the blue corner. For each box, set
   the text, font, weight, maximum size, colour and alignment. Text automatically shrinks
   to fit its box. Turn on **Wrap onto several lines** for headlines and goalscorer lists.
4. Click a **{field}** on the right to insert live data, e.g. `{home_score} – {away_score}`.
   Change the example values to test long team names or headlines.
5. **Save template**, then press **Turn on** on its card.

Two extra box options help with tables and highlights:

* **Box type → Highlight bar** draws a filled rectangle (colour plus opacity), e.g.
  behind Arsenal's row in the table.
* **Show → when {field} has a value** only draws the box when that field isn't empty.
  The table template uses this with `{row2_us}` and similar fields to highlight
  Arsenal's row, wherever Arsenal sit in the table.

To see a real story before you turn a template on, use **Actions → Test an auto story**.
Pick a template, leave *post* unticked, and the log shows a link to the image, made with
real data from the latest match or article. Tick *post* to publish it for real.

Rights: the Arsenal crest and agency photos belong to others. Only put them in your
background if your account is allowed to use them. Headlines are used as short text only.

### Live data fields

| Field | Example | Templates |
|---|---|---|
| `{home_short}` `{away_short}` | Arsenal, Chelsea | match |
| `{home_team}` `{away_team}` | Arsenal FC, Chelsea FC | match |
| `{home_tla}` `{away_tla}` | ARS, CHE | match |
| `{opponent}` `{opponent_full}` | Chelsea, Chelsea FC | match |
| `{home_away}` | HOME / AWAY (for Arsenal) | match |
| `{competition}` `{matchday}` | Premier League, Matchday 17 | match |
| `{date}` `{date_long}` | Sat 20 Dec, Saturday 20 December | all |
| `{kickoff_times}` | 3:30 PM UTC · 10:30 AM EST (EDT in summer) | match |
| `{kickoff_utc}` `{kickoff_est}` | 3:30 PM UTC, 10:30 AM EST | match |
| `{kickoff_time}` `{tz}` `{kickoff_uk}` | 10:30 AM, EST, 3:30 PM (your `TIMEZONE`, and UK time) | match |
| `{team}` | Arsenal / Arsenal Women | match |
| `{venue}` | Emirates Stadium (when the data includes it) | match |
| `{home_score}` `{away_score}` `{score}` | 2, 1, 2–1 | half/full-time |
| `{arsenal_score}` `{opponent_score}` | 2, 1 | half/full-time |
| `{result}` | WIN / DRAW / LOSS | full-time |
| `{penalties}` | Pens 5–4 (empty if no shoot-out) | full-time |
| `{home_scorers}` `{away_scorers}` | Saka 23' … (only if the free data includes scorers) | full-time |
| `{headline}` `{summary}` | the article title, and its short description (up to about 150 characters, cut at a sentence or word) | headline |
| `{source}` `{published}` | Arsenal.com, 13 Dec, 3:05 PM | headline |
| `{table_title}` `{after_match}` | PREMIER LEAGUE TABLE, After Chelsea 1–3 Arsenal | table (plus all full-time fields) |
| `{arsenal_position}` `{arsenal_points}` | 2nd, 38 | table |
| `{row1_pos}` … `{row5_pos}`, `{rowN_team}`, `{rowN_played}`, `{rowN_won}`, `{rowN_draw}`, `{rowN_lost}`, `{rowN_gd}`, `{rowN_pts}` | 2, Arsenal, 17, 12, 2, 3, +20, 38 | table |
| `{rowN_us}` | "1" on Arsenal's row, empty otherwise (use with **Show when**) | table |

Fonts available: Anton, Bebas Neue, Archivo Black, Oswald, Montserrat and Inter. All are
free under the SIL Open Font License; the licences are in `fonts/`.

### Auto-story settings (repository variables, all optional)

| Name | Default | What it does |
|---|---|---|
| `PREVIEW_HOURS` | `3` | Only used if `settings.json` is missing; set preview timing on the Insights page |
| `AI_MODEL` | `claude-haiku-5-5` | Claude model for the weekly summary |
| `NEWS_FEEDS` | The Athletic Arsenal feed | Comma-separated RSS feeds or news web pages, e.g. `https://www.arsenal.com/news/all/1` |
| `NEWS_KEYWORD` | (none) | Only use articles containing this word |
| `MAX_NEWS_PER_RUN` | `3` | Most headline stories per 5-minute check |
| `TEAM_ID` | `57` | football-data.org team (57 = Arsenal) |
| `CLUB_MEN_TEAM_ID` | `4dsgumo7d4zupm2ugsvm4zm4d` | arsenal.com id of the men's team |
| `CLUB_WOMEN_TEAM_ID` | `5rurqie3qt1qav9ir5mkqinn` | arsenal.com id of the women's team |
| `FEED_WEEKDAY` | `0` | Day for the weekly feed post: 0 = Monday … 6 = Sunday |
| `FEED_TIME` | `09:00` | UK time for the weekly feed post |
| `FEED_PHOTOS` | `club` | `club`: feed slides use the newest arsenal.com photo for that team; `off`: always the template's photo |
| `CLUB_POSTS` | `on` | `off`: no club-post stories; half-time and full-time come from arsenal.com's data |
| `CLUB_IG_MEN` / `CLUB_IG_WOMEN` | `arsenal` / `arsenalwfc` | Instagram accounts watched during matches |
| `PRIVATE_MODE` | – | `on`: works with a private repository, see [Privacy](#privacy) |
| `LIVE_LOOKAHEAD_HOURS` | `5` | Match day mode starts when a preview is due within this many hours |
| `PLAYER_ACCOUNTS` | – | Players' Instagram usernames for player post stories, comma-separated |
| `MAX_QUOTES_PER_DAY` | `4` | Most player post (quote) stories a day |
| `PLAYER_CHECK_MINUTES` | `15` | How often players' accounts are checked |
| `NEWS_PHOTOS` | `club` | Photo for news sites' headline stories: `club` (arsenal.com photo of the player, else template background), `article` or `none` |
| `MAX_NEWS_PER_DAY` | `8` | Most headline stories a day |
| `LIVE_SCORE_GOALS` | `on` | Also post goals from arsenal.com's live score (checked every minute during matches), for goals the club's caption doesn't make clear |
| `CLUB_GOAL_WAIT_SECONDS` | `90` | After arsenal.com shows a goal, how long to wait for the club's post (which names the scorer and minute) before posting from the score alone. `0` is fastest |
| `CLUB_APP_VERSION` | `2.10.1` | Website version sent to arsenal.com. Only change it if arsenal.com requests start failing after a site update. |

---

## Headline photos and video backgrounds

**Headline stories** use the article's own photo as a full-screen background (for
arsenal.com, the club's ready-made 1080 × 1920 version; for other sources, the page's
preview image). The template has `"photo": "article"`; its background image is the back-up
when an article has no photo. A **fade** (editor → *Photo*: colour, strength, height) darkens
the bottom so the headline and summary stay readable.

To put the photo in a **window** of your own design (e.g. the top part of a Canva
template): export the design from Canva as a PNG with a transparent background where the
photo should show, upload it with **Change frame (PNG)**, then tick **Fit the photo into an
area** and set the window's position and size (X, Y, width, height, in pixels of the
1080 × 1920 story). For a wide window the bot uses the club's landscape version of the photo.
The editor shows a grey "ARTICLE PHOTO" placeholder there, because the real photo is only
known when a story is made.

**Video backgrounds:** any story template except the headline (which uses the article
photo) can have an animated background. In the editor choose **Upload video background**
and pick an MP4 or MOV, e.g. a Canva export: 1080 × 1920, up to 60 seconds, ideally under
20 MB (the dashboard accepts up to 25 MB). The video plays behind the text while you edit.
When a story is made, the bot lays the live text (and any fade, wash and frame) over your
video with ffmpeg and posts it as a **video story**; any music in the video is kept. Each
video story takes roughly 20–40 seconds longer than an image one. **Remove video** goes back
to the image background. Feed posts stay images.

## Club posts (goals, half-time, full-time, line-ups)

During a match the bot watches the club's own Instagram feed: **@arsenal** for the men's
matches and **@arsenalwfc** for the women's. When they post a goal, half-time,
full-time or team-news update, the bot posts a story on **your** templates: their
images are never used. It reads the details from the caption, and opponent,
competition and venue from the fixture list.

| Their post | Recognised by | Your story (men's / women's) | Fields from the caption |
|---|---|---|---|
| Goal | "GOAL", or ⚽ with a minute | `goal` / `goal-women` | `{scorer}`, `{scorer_surname}`, `{minute}`, `{score}`, `{score_line}` |
| Half-time | "HALF-TIME" / "HT" and a score | `halftime` / `halftime-women` | `{home_score}`, `{away_score}`, `{score}`, `{arsenal_score}`, `{opponent_score}` |
| Full-time | "FULL-TIME" / "FT" / "FINAL WHISTLE" and a score | `fulltime` / `fulltime-women` | as half-time, plus `{result}` |
| Line-ups | "TEAM NEWS", "LINE-UP", "STARTING XI" | `lineup` / `lineup-women` | `{lineup}`, `{bench}`, `{player_1}`…`{player_11}`, `{lineup_or_teaser}` |

* **Goals:** the bot reads the club's goal posts (`GOAL!`, `⚽`, or a score line like
  `🔴 2-0 🔵 (32)`) and keeps a running score, so replays aren't posted twice. It also
  checks arsenal.com's live score every minute: if Arsenal score and the club hasn't posted
  within 90 seconds, it posts the goal anyway, with **GOAL** and the score in place of the
  scorer and minute.
* **When:** on match days the bot switches to *match day mode*: the first run that sees
  a preview due within 5 hours (`LIVE_LOOKAHEAD_HOURS`) stays awake, doing the bot's usual
  jobs every 5 minutes, so the preview, half-time and full-time stories go out on time
  even if GitHub skips its scheduled runs. From 90 minutes before kick-off until 2 h 45 min
  after it also checks the club's Instagram every minute, so a story follows the club's
  post within a minute or two. Before GitHub's 6-hour job limit it starts a fresh run to
  carry on, until the last match of the day is over.
* **Only feed posts and reels:** Instagram doesn't let any app read another account's
  stories, so updates the club only puts in its stories aren't seen.
* **Scores** are read in home–away order, as the club writes them. **Scorers** are
  matched against player names from recent arsenal.com articles, so full names appear
  even when the caption only has a surname.
* **Line-ups:** clubs usually put the XI in the image, not the caption. When the names
  aren't in the caption, `{lineup_or_teaser}` says "Team news is in".
* When the bot first watches an account, it marks the posts already there as seen, so
  nothing old is reposted. Each half-time, full-time and line-up story is posted once
  per match.
* **Full-time back-up:** if the club hasn't posted full-time within 30 minutes of
  arsenal.com marking the match as finished, the full-time story is made from that data.
* **Club posts seen** (in the Auto stories panel) lists every post the bot saw and what
  it did with it, e.g. "posted as Goal" or "skipped: no score in the caption".
* **Test a club post** (Actions): pick the account and paste a post's link (or leave it
  empty for their latest post). The log shows what the bot read and a link to the story
  image. Tick *post* to publish it.
* Needs a Unified Login (Facebook) token, which is what step 3 sets up. Set the variable
  `CLUB_POSTS` to `off` to go back to half-time and full-time from arsenal.com's data.

## Player post stories

When an Arsenal player posts on Instagram, the bot makes a story with their words: a recent
arsenal.com photo of the player, with a card like the ones fans share (profile picture,
name, tick, @handle and the caption, emoji included). The words are always exactly what
the player wrote: the bot never writes, shortens or changes them.

Left out: adverts and paid partnerships (#ad, discount codes…), posts with no words (only
emoji or tags), captions too long for a card (over 280 characters), and posts more than
12 hours old. Accounts are checked every 15 minutes, and quote stories share a limit of
4 a day (`MAX_QUOTES_PER_DAY`).

**Set up:**

1. Run **Actions → Check player accounts**. It confirms each Instagram username, shows the
   name and followers (to spot fan or fake accounts), and ranks them by how often they post
   usable captions. Add any usernames you like to the list before running it.
2. Copy the suggested list into a repository **variable** `PLAYER_ACCOUNTS`, e.g.
   `kaihavertz29,bukayosaka87` (Settings → Secrets and variables → Actions → Variables).
3. In the dashboard (**News** tab), check the **Player post** template. Its *Post card*
   settings set the card's position, width, colours, text size, the blue tick and the
   @handle. Then run **Actions → Test an auto story** with `playerpost` to see one.

Only public professional (creator or business) accounts can be read, and reading other
accounts needs a Unified Login token (the same as for @arsenal's posts). The first time the
bot looks at an account it only notes the existing posts, so nothing old is posted.

---

## Story tags (testing)

The plan: a dashboard list of everyone who tagged you in their story during a match, with a
button that opens each one in Instagram so you can **Add to your story** in one tap. (The bot
can't repost them itself: Meta's rules don't allow apps to keep a copy of someone else's story.)

First, check that Meta lets your app see tags from fans:

1. **Turn on message access** in the Instagram app: *Settings → Messages and story replies →
   Message controls → Connected tools → Allow access to messages*.
2. **Add the messaging permission to your token.**
   * *Unified Login* (most apps): Meta App Dashboard → *Use cases → Customize → API setup
     with Unified login* → edit your configuration, add `instagram_manage_messages`, save,
     then **Generate token** again.
   * *Instagram Login* (token starts with `IG`): on *API setup with Instagram login*, approve
     `instagram_business_manage_messages` and generate a new token.
3. Paste the new token into the `IG_ACCESS_TOKEN` secret (*Settings → Secrets and variables →
   Actions*). Your existing stories keep working with it.
4. Ask a friend who **isn't** a tester on your Meta app to tag you in a story. After a minute,
   run **Actions → Check story tags → Run workflow**.

The log shows counts only, with usernames shortened (Actions logs are public on a public repo).
If your friend's tag shows up, the dashboard list can be built. If the check says the app
needs **Advanced Access**, Meta wants App Review and business verification before an app can
read messages from people outside the app.

---

## Feed posts (Fixtures this week)

The **Feed posts** tab in the Auto stories panel has two 1080 × 1350 templates: a men's
slide and a women's slide. Every **Monday at 9:00 AM UK time** the bot posts **one
carousel** to your feed: the men's slide first, then the women's. It posts automatically,
with no approval step.

* **Fixtures:** each slide lists that team's matches from Monday to Sunday, one line per
  match, e.g. `DEC 16: INTER WOMEN (A)`. They come from arsenal.com's match data, with
  football-data.org as the back-up for the men's team. A team with no matches that week
  is left out, and a week with only one slide becomes a normal single-image post.
* **Photo:** each slide uses the main photo of the newest arsenal.com article tagged for
  that team (Men or Women), in the best portrait size the club provides, cropped to 4:5.
  Designed graphics such as fixture and ticket cards are skipped, as are academy articles.
  If no suitable photo is found, the slide uses the photo set in its template (*Edit
  template → Change back-up photo*). Set the variable `FEED_PHOTOS` to `off` to always use your own.
* **Wash and frame:** a tint over the photo (colour and %, under *Photo* in the editor)
  and your frame on top: a transparent PNG at 1080 × 1350, e.g. the red "FIXTURES THIS
  WEEK" bar and dots exported from Canva (*Change frame (PNG)*).
* **Text:** `{fixture_1}` … `{fixture_4}` (one line each, in capitals), plus
  `{fixture_lines}`, `{fixture_count}`, `{team}` and `{week}` (e.g. 14–20 DEC). The
  default template has a white bar behind each line that only appears when that line has
  a match (*Show → when {fixture_2} has a value*), so the white box grows with the number
  of matches.
* **Caption and team names:** edit both under the templates. `{fixture_text}` in the
  caption becomes the week's matches for both teams. arsenal.com uses official names
  ("Internazionale", "Tottenham Hotspur"); common ones are shortened automatically, and
  you can add your own as `Official name = Short name`.

Turn a slide on with its card's **Turn on** button. To see the real post first, run
**Actions → Test the feed post** (this week or next week). Leave *post* unticked and the
log shows links to the images and the caption.

If arsenal.com is unreachable on Monday morning, the bot keeps trying every 5 minutes.
After 3 hours it posts whatever slides it can make (the men's from football-data.org), and
it gives up at midnight. Instagram errors are retried up to 3 times. `feed_state.json`
records each week's post so nothing posts twice.

## Insights and experiments

The **Insights** panel on the dashboard shows how your stories perform.

**How the numbers are collected.** Instagram only keeps story numbers for 24 hours. So
every 5-minute run saves snapshots about **1, 6 and 23 hours** after each story is posted,
for scheduled and automatic stories alike. The 23-hour snapshot is the final one. Saved:
reach (unique accounts), views, replies, shares, and taps forward, back and exit.
**Exit rate** is exits divided by reach; lower means people kept watching.

**What you see:**
* Summary tiles: stories, average reach, average exit rate.
* A reach chart for the last 28 days. Hover for details, or open *Show as table*.
* Averages per story type, and your experiments.

**Experiments:**
* **A/B test a design:** press **A/B test** on any auto-story card. That makes a copy
  called version B and opens it in the editor, where you change the design. The bot
  then alternates between A and B. **Show B** flips the card preview, and **Stop test**
  ends it.
* **Test preview timing:** on the Insights panel, pick another lead time (e.g. 1 hour)
  and press **Start timing test**. Matches alternate between the two times.

**Weekly summary (every Monday, or Run analysis now):**
1. The statistics come first. Two versions are compared with a permutation test. A
   winner is only named once each side has at least 5 stories and the result is at least
   90% certain. Otherwise it says "no winner yet".
2. The statistics produce a short list of safe actions, e.g. "make version B the main
   design", "keep A and end the test" or "post previews 1 hour before kick-off".
3. Claude reads the numbers and writes a plain-English summary with up to 3
   recommendations. It can only point to actions on that list; anything else is thrown
   away, and it's told never to invent numbers.
4. You press **Apply** if you agree. Nothing changes on its own.

Good to know:
* Instagram withholds numbers for stories with very few viewers ("not enough viewers").
  Those stories are counted but not measured.
* Instagram notes its numbers can be delayed by up to 48 hours, so the newest stories
  may change slightly.
* Reach depends on more than design: big wins draw more viewers than draws. Results get
  more trustworthy as experiments run across more matches.
* The weekly summary sends Claude only aggregated numbers and story labels, such as
  headlines and match names. It never sends your tokens or images.

---

## Using it

* **Add stories:** drag files in (or tap to pick them on your phone). Set a time on
  each one, or set *First story at* plus *Then every* and click **Apply times to all**.
  Notes are only for you; they aren't posted.
* **Timing:** GitHub runs the job every 5 minutes, and sometimes several minutes late at
  busy times. Expect stories to go live within about 5–20 minutes of the time you set.
  Use **Check now** to post something that's due right away.
* **Status:** *Scheduled → Posting soon → Posted*. Problems show the reason on the card.
  GitHub also emails you when a story fails for good.
* **Change or delete** anything that hasn't posted yet from the *Upcoming* list.
  Deleting also removes the file from the repo.

### What the API can't do

The API publishes the image or video itself. Stickers, polls, music, mentions and link
stickers can't be added, so put text and graphics into the image before you upload it.

### Editing the schedule by hand (optional)

`schedule.csv` is a plain spreadsheet you can edit on GitHub or in Excel:

```csv
id,post_at,media,note
promo1,2027-01-10T09:00:00-05:00,media/promo1.jpg,January promo
promo2,2027-01-10 18:30,media/promo2.mp4,uses the TIMEZONE variable
```

* `media` is a file in the repo's `media/` folder: **.jpg/.jpeg** images (Instagram's API
  accepts only JPEG) or **.mp4/.mov** videos.
* `id` is any unique name. If you leave it blank, the time plus the file name is used.
* Don't edit `status.json`; the bot writes it.

### Limits

* Instagram allows a limited number of API posts per account per rolling 24 hours (Meta's
  docs say 50–100), which is far more than most story schedules need.
* Videos: keep them under 60 seconds and 100 MB (GitHub's file limit). 9:16 MP4 (H.264)
  works best.

---

## Privacy

* Your **Instagram and GitHub tokens are never public**. They live in encrypted GitHub
  secrets or only in your own browser.
* While the repo is public, **anyone who finds it can see upcoming media, the numbers and the
  schedule before it's posted**.
* It can be made private without paying, with the scheduler app's help. Do it in this order, away from a match:
  1. Install the newest version of the scheduler app.
  2. Add a repository variable `PRIVATE_MODE` with the value `on`. Instagram now gets its pictures from the app,
     and the robot runs on GitHub's smallest machine in runs of at most 15 minutes.
  3. Let a scheduled story and a whole match go by while the repo is still public, and check that they posted.
  4. **Settings → General → Danger zone → Change visibility → Private**. The old dashboard page stops working; the
     app does everything it did.
* To go back: make the repo public first, then delete the variable.
* A private repo has a free allowance of minutes each month (**Settings → Billing** in your account shows what is
  used). When it runs out, posting stops until the next month unless a budget allows a little spending.
* The code is not free to reuse: see [COPYRIGHT.md](COPYRIGHT.md).

## Troubleshooting

| What you see | Fix |
|---|---|
| *Waiting for upload* | GitHub Pages hasn't published the file yet, usually for 1–2 minutes after upload. Check **Settings → Pages** is on. It retries automatically. |
| `account type: MEDIA_CREATOR` in *Check setup* | Switch the Instagram account to Business (see *Before you start*). |
| `Invalid OAuth access token` / `code 190` | The token expired or was revoked. Generate a new one (step 3) and update `IG_ACCESS_TOKEN`. |
| "This token has no Instagram account assigned" | Generate the token again and tick your Instagram account when Meta asks which accounts to share. The account must be in the same business portfolio as the app. |
| No *API setup with Unified login* option in Meta | The app isn't connected to a business portfolio. Create one at business.facebook.com and connect the app to it under *App settings → Basic*. |
| Error mentioning the media/format | Images must be JPEG (the dashboard converts them). Videos should be MP4/MOV under 60 s. |
| Insights page stays empty | Your Instagram token needs the `instagram_business_manage_insights` permission: generate a new token (step 3) and update `IG_ACCESS_TOKEN`. Numbers appear about an hour after a story posts. |
| "Too few viewers" on stories | Instagram hides numbers for stories with very few viewers. Nothing to fix; they're skipped in averages. |
| Weekly summary says "statistics" instead of Claude | `ANTHROPIC_API_KEY` is missing or the API call failed. Check the *Weekly insights* run log. |
| No match stories | Check that the template is turned on, in the right tab (men's or women's). *Check setup* shows the next matches the bot can see from each source. |
| `arsenal.com data` errors | arsenal.com may have changed its site. Women's and cup stories pause until it's fixed; men's league stories continue if `FOOTBALL_DATA_TOKEN` is set. |
| Auto story image looks wrong | Open the template in the editor. The preview uses the same layout as the bot. Or run *Test an auto story* without posting. |
| *Missed* | The job couldn't post within `LATE_LIMIT_HOURS` of the scheduled time. Reschedule by adding it again. |
| Stories post hours late, or match stories are missing | GitHub skipped scheduled runs (check the times in the Actions tab). Set up the outside timer in step 10. Match day mode covers match stories once any run happens in the 5 hours before the preview; raise `LIVE_LOOKAHEAD_HOURS` if GitHub's gaps are longer. |
| Nothing happens at all | Actions tab: make sure workflows are enabled. GitHub pauses scheduled jobs in repos with no activity for 60 days; posting and uploading count as activity, and you can re-enable the job from the Actions tab. |
| Dashboard says *permission* errors | The dashboard token needs **Contents: Read and write** on this repo (and **Actions** for *Check now*). |

## Files

| File | Purpose |
|---|---|
| `index.html` | The dashboard (served by GitHub Pages) |
| `schedule.csv` | What to post and when |
| `status.json` | What happened (written by the bot) |
| `media/` | Your images and videos |
| `scripts/post_stories.py` | Publishes due stories (`--check` tests your setup) |
| `scripts/refresh_token.py` | Renews the Instagram token |
| `scripts/auto_stories.py` | Auto stories: watches matches and news, posts template stories |
| `scripts/webpage_news.py` | Reads news from ordinary web pages such as arsenal.com |
| `scripts/club_posts.py` | Stories from @arsenal / @arsenalwfc posts during matches (match live mode) |
| `scripts/feed_posts.py` | The weekly "Fixtures this week" feed post |
| `feed_state.json` | What the feed-post bot has posted (written by the bot) |
| `scripts/arsenal_api.py` | Reads fixtures, live scores and the women's table from arsenal.com |
| `scripts/render.py` | Draws templates (same layout rules as the dashboard preview) |
| `templates/` | The auto-story templates (JSON + background image); women's ones end in `-women` |
| `fonts/` | Fonts for templates, with their licences |
| `auto_state.json` | What the auto-story bot has posted (written by the bot) |
| `scripts/insights.py` | Collects story numbers, runs the statistics, writes the weekly summary |
| `insights.json` | Story numbers and the latest weekly analysis (written by the bot) |
| `settings.json` | Preview timing, timing test and applied recommendations (written by the dashboard) |
| `.github/workflows/*.yml` | The scheduled jobs (posting every 5 minutes, *Weekly insights* on Mondays, token refresh), plus *Check setup* and *Test an auto story* |
