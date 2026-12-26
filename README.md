# Queenstown golf trip flights

A web page that tracks return fares for the trip. GitHub checks the prices once
a day, saves them, and republishes the page. No computer needs to be on.

## Set it up (once)

1. **Get a price key.** Sign up for the free plan at <https://serpapi.com> and
   copy your API key. The free plan allows 250 searches a month; the daily
   prices use 3 a day, about 93 a month, and return flights and bag fares use some
   of the rest.
2. **Put this folder on GitHub.** In GitHub Desktop: *File > Add local
   repository* and choose this folder. Type a summary such as "First version" at
   the bottom left and click *Commit to main*. Then click *Publish repository*,
   with "Keep this code private" unticked (free GitHub Pages needs a public
   repository). The first run under *Actions* will fail because Pages isn't on
   yet; that's expected.
3. **Turn on Pages.** On github.com, open the repository, then *Settings >
   Pages*, and set *Source* to **GitHub Actions**.
4. **Add the key.** *Settings > Secrets and variables > Actions > New repository
   secret*. Name it `SERPAPI_KEY` and paste the key as the value. Don't put the
   key in any file.
5. **Run it.** *Actions > Update flight prices > Run workflow*. After a few
   minutes the page is at `https://<your-username>.github.io/<repository-name>/`.

It then runs every day at about 6:17 am Queensland time (7:17 am in Melbourne
during daylight saving). GitHub sometimes starts scheduled runs late or skips
them, so there are backup runs at 10:17 am and 2:17 pm. They only search if that
day's prices are missing.

## Change the trip

Edit `site/trip.json` for the dates, cities, or number of people. Only flights
that land on the `depart` date and leave on the `return` date count. Changing the
dates or currency starts a new price history at the next check. Each extra city
or destination adds searches: departure cities x destinations x 31 must stay
under 250 a month on the free plan.

## Files

| File | What it does |
| --- | --- |
| `site/index.html` | The page |
| `site/trip.json` | Trip details |
| `site/data/prices.json` | Saved prices, written by the daily run |
| `site/data/weather.json` | Typical early-May weather, and the location for the live forecast |
| `scripts/fetch_prices.py` | Gets the prices |
| `.github/workflows/update-prices.yml` | The daily schedule and publishing |

## Bag costs

Every price on the page includes one checked bag each way. The page uses the bag
cost Google shows for a flight when there is one. Otherwise it uses `eachWay` for
that airline under `bags` in `site/trip.json`, in Australian dollars per person.

Jetstar's figure is an estimate. Once you see the real price while booking, change
its `eachWay`, set `estimate` to `false`, push, and run the workflow.
