# The page for the phone

When you turn on *Alerts on my phone*, your board shows a code. The phone opens a small page with it, you allow alerts there, and the
page passes the phone's alert address to your board. These are the files of that page, as ftask.dev serves them at `/phone/`. They are
here so that you can read what the page does, and serve it yourself if you would rather not rely on ftask.dev.
[How the alerts work](../../docs/REFERENCE.md#alerts-on-your-phone).

What is in it:

* `public/phone/page.html`, `page.js`, `page.css`: the page. It asks the browser for an address at its maker's alert service, made for
  your board's key alone, and leaves it in the mailbox.
* `public/phone/sw.js`: the page's worker in the phone's browser. It shows a fixed sentence when your board sends an (empty) alert:
  one for the first alert, one for every other. If the browser changes the alert address, it says once that the phone has to be connected again.
* `functions/phone/[id]/`: serves the page and its manifest at `/phone/<code>/`, with strict headers.
* `functions/api/phone/[token].js`, `d1/phone.sql`: the mailbox. The page leaves the address there; only the board that made the code can
  fetch it and have it deleted. It can be fetched for 25 minutes.
  One network may leave 30 addresses in an hour; after that it is refused at almost no cost to the database. An IPv6 network is
  a /64 here, and one customer can hold hundreds or thousands of those. So this does not stop somebody determined from filling the mailbox (about 20,000
  addresses, for about half an hour) or from using up the day's requests or database work of a free plan. If that happens to you, add a rate limiting rule for `/api/phone/` at your host.
* `sweep/`: deletes what was not fetched, every five minutes.
* `public/phone/index.html`: the help page that ftask.dev shows at `/phone/`. Change its words to yours.

## Serve it yourself

It needs an address with https, and it runs as it is on Cloudflare Pages with a D1 database (both have a free plan). With
[wrangler](https://developers.cloudflare.com/workers/wrangler/) installed and signed in:

```sh
wrangler d1 create ftask-phone                      # prints the id of the database: put it in wrangler.toml and sweep/wrangler.toml
wrangler d1 execute ftask-phone --remote --file d1/phone.sql
wrangler pages project create my-ftask-phone-page --production-branch main
wrangler pages deploy public --project-name my-ftask-phone-page --branch main
wrangler deploy -c sweep/wrangler.toml
```

Then name the address in `alerts.json` in ftask's settings folder, and connect your phone with a new code:

```json
{"phone_page": "https://my-ftask-phone-page.pages.dev"}
```

The page uses the font and the icon of ftask.dev (`/fonts/mona-sans.woff2`, `/icon.svg`). Without them it shows in the phone's own
font; add them to `public/` if you want them. Another host than Cloudflare needs the two functions and the clean-up written for it: they
are short, and the comments at their top say what each must do.
