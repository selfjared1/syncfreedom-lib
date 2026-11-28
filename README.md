# syncfreedom

Use [python-quickbooks](https://pypi.org/project/python-quickbooks/) with the QuickBooks Online companies you have
connected on [SyncFreedom.com](https://syncfreedom.com), without building an OAuth flow of your own.

python-quickbooks is well documented, but before you can use it you normally need a web app that collects Intuit's
authorization codes and keeps refreshing tokens. SyncFreedom does that part. You connect a company once in the
SyncFreedom dashboard, and your scripts send their QuickBooks requests through SyncFreedom, which adds Intuit's token on
its own server. Your scripts never handle a token.

The goal is to make Python more accessible to accountants: write the accounting utility, not the OAuth plumbing.

## Install

    pip install -U syncfreedom

You need an active SyncFreedom QuickBooks Online plan and at least one connected company. Upgrading from 1.x? See
[Upgrading from 1.x](#upgrading-from-1x).

## Create an API key

In the SyncFreedom dashboard, open **API keys** and create a key. It starts with `sf_live_`. Give it only the
permissions your script needs:

| Permission | Lets a script |
| --- | --- |
| **Read** | Query, get records, run reports, download PDFs. Always on. |
| **Create** | Add records and upload attachments. |
| **Update** | Change records, void them, and email them with `send`. |
| **Delete** | Delete records. |

A report-only script needs Read alone. You can revoke a key at any time without touching your password or other keys.

Save the key once, outside your code, in a file named `config.ini` in the folder you run your scripts from, or
`.syncfreedom.ini` in your home folder (see
[config.ini.sample](https://github.com/selfjared1/syncfreedom-lib/blob/main/config.ini.sample)):

```ini
[SYNCFREEDOM_CREDENTIALS]
api_key = sf_live_XXXXXXXX
```

The package finds it on its own. When no key is passed in code, it looks in this order:

1. The `SYNCFREEDOM_API_KEY` environment variable.
2. The file named by `SYNCFREEDOM_CONFIG`, if set. Otherwise `config.ini` in the working folder, then
   `~/.syncfreedom.ini`. A file without a `[SYNCFREEDOM_CREDENTIALS]` section is skipped.

A config file that mentions `[SYNCFREEDOM_CREDENTIALS]` but can't be read is an error, never skipped, so a typo
can't quietly sign you in with a different file's account. Save the file as UTF-8. UTF-16, which PowerShell 5.1's
`>` writes, also works.

## Use it

Use `SyncFreedomQuickBooks` anywhere python-quickbooks expects its `QuickBooks` client. Name the company by its realm
id, which you can copy from the **Companies** page on syncfreedom.com:

```python
from quickbooks.objects.customer import Customer
from syncfreedom import SyncFreedomQuickBooks

qb = SyncFreedomQuickBooks(company_id="4620816365170156840")
customers = Customer.all(qb=qb)
```

The realm id never changes. Two shortcuts are also available:

- `SyncFreedomQuickBooks(company_name="Acme Hardware")`: by name, ignoring case. Names can change and can be shared;
  if two companies share the name, it raises `AmbiguousCompanyError` with both realm ids rather than guess which books
  to write to.
- `SyncFreedomQuickBooks()`: the account's only connected company. With more than one, the error lists their names
  and realm ids.

To pass the key from code instead, use `api_key="sf_live_..."`, or `credentials=`: a dict, a ConfigParser section, or
the path of an ini file.

Everything python-quickbooks does works: queries, reports, change data capture, creating, updating, voiding and
deleting records, batches, attachments (`upload`), PDFs and `send`. The one exception is `get_current_user()`, which
reads Intuit's appcenter and isn't available through SyncFreedom.

### Work with several companies

```python
from quickbooks.objects.customer import Customer
from syncfreedom import SyncFreedomQBOConnections, SyncFreedomQuickBooks

for company in SyncFreedomQBOConnections():
    if company.status != "connected":
        continue  # needs reconnecting under Companies in the dashboard
    qb = SyncFreedomQuickBooks.from_connection(company)
    print(company.qbo_company_name, len(Customer.all(qb=qb)))
```

Each company has `realm_id`, `qbo_company_name`, `status` (`"connected"` or `"needs_reauth"`) and `sandbox`.
`get_from_realm_id()` and `get_from_company_name()` pick one, and `company_name_list` lists the names.

## Reads, credits and budgets

Intuit charges SyncFreedom for each read, so SyncFreedom counts them per company:

- Every company includes **400 reads a month** with the QuickBooks Online plan.
- Past that, reads use prepaid **credits** at $0.014 a read. Add credits, turn on autofill, and set monthly budgets for
  the account, a company or an API key in the dashboard.
- Queries, gets, reports and PDFs are reads. Creating, updating and deleting records keeps working when reads run out.

The company list shows where you stand:

```python
from syncfreedom import SyncFreedomQBOConnections

connections = SyncFreedomQBOConnections()
print("Credit balance: $", connections.credit_balance)  # a Decimal
for company in connections:
    print(company.qbo_company_name, company.reads_this_month, "reads this month,",
          company.included_left, "included left,", company.paid_reads_this_month, "paid")
```

`qb.connection` gives the same figures for one client's company. When a read can't go ahead, the package raises
`InsufficientCreditsError` (no included reads or credits left) or `BudgetReachedError` (a monthly budget is reached;
the message says which).

## Long jobs and retries

SyncFreedom refreshes each connection with Intuit itself, so a script can run for as long as it needs with one client.

If SyncFreedom or Intuit is briefly unavailable (a dropped connection, a timeout, HTTP 502, 503 or 504, or Intuit's
own 429), **reads** are tried again up to 3 times. The package waits as long as the server's `Retry-After` asks, at
most 2 minutes, or else 2, 4 and 8 seconds. Change the number of tries with `retries=`; `retries=0` turns this off.
Certificate and proxy errors are not retried, because they don't fix themselves.

**Writes and batches are never retried**, because a write that reached QuickBooks before the connection dropped would
run twice. To retry a write safely yourself, give it python-quickbooks' `request_id`, which QuickBooks uses to
recognize a repeat:

```python
import uuid

customer.save(qb=qb, request_id=str(uuid.uuid4()))  # reuse the same request_id when you retry this save
```

QuickBooks requests wait up to 130 seconds for an answer, enough for slow reports, and give up after 10 seconds if
SyncFreedom can't be reached. `timeout=` sets one limit for both. Redirects are never followed, so the API key only ever
goes to the server you set.

## Errors

When SyncFreedom refuses a request itself, the package raises a `syncfreedom.SyncFreedomError`, with SyncFreedom's
message in `.detail`, its error code in `.error` and the HTTP status in `.status_code`:

| Error | When |
| --- | --- |
| `AuthenticationError` | The API key is missing, wrong or revoked (401). |
| `SubscriptionInactiveError` | The QuickBooks Online plan is not active (402). |
| `InsufficientCreditsError` | A read with the company's included reads used up and no credits left (402). Writes still work. |
| `BudgetReachedError` | A read would go over a monthly budget; the message names it (402). |
| `PermissionDeniedError` | The key lacks the permission this request needs; `.missing_permission` says which (403). |
| `RegulatedIndustryError` | The account declared a regulated industry, so QuickBooks Online can't be used (403). |
| `CompanyNotFoundError` | The company is not connected under this account, or may need reconnecting (404). Also a `ValueError`. |
| `AmbiguousCompanyError` | Two companies share the name asked for; pass `company_id`. Also a `ValueError`. |
| `NeedsReauthorizationError` | Intuit refused the connection; reconnect it in the dashboard (409). |
| `RequestTooLargeError` | The request is over 100 MB (413). |
| `RateLimitedError` | SyncFreedom asked to slow down; wait `.retry_after` seconds (429). |
| `IntuitUnavailableError` | Intuit did not answer, even after retries; try again after `.retry_after` seconds (503). |

```python
from quickbooks.objects.customer import Customer
from syncfreedom import InsufficientCreditsError, NeedsReauthorizationError, SyncFreedomQuickBooks

qb = SyncFreedomQuickBooks(company_id="4620816365170156840")
try:
    customers = Customer.all(qb=qb)
except NeedsReauthorizationError:
    print("Reconnect this company at syncfreedom.com.")
except InsufficientCreditsError:
    print("Add credits at syncfreedom.com, or wait for next month's included reads.")
```

Errors from QuickBooks itself, such as a validation error on an invoice or Intuit's own rate limit, are
python-quickbooks' own exceptions, exactly as without SyncFreedom. Network problems that last past the retries raise
the usual `requests` exceptions.

## Sandbox and local servers

SyncFreedom knows which companies are sandbox companies and sends their requests to Intuit's sandbox, so there is
nothing to set. SyncFreedom also chooses the QuickBooks minor version unless you pass `minorversion=`.

To point the package at another SyncFreedom server, such as one running locally, pass `base_url="http://127.0.0.1:8000"`,
set the `SYNCFREEDOM_URL` environment variable, or add `base_url = http://127.0.0.1:8000` to the config file's
`[SYNCFREEDOM_CREDENTIALS]` section. The API key is only ever sent to that server.

## Other languages

Any QuickBooks client that lets you set its base URL can use SyncFreedom's proxy with an API key. See
[QuickBooks Online from your own scripts](https://syncfreedom.com/docs/qbo-token-api/).

## Upgrading from 1.x

SyncFreedom no longer hands out QuickBooks tokens. In 2.0, every request goes through SyncFreedom instead, which is
what Intuit's developer terms require and what lets SyncFreedom count reads. Most scripts need only these changes:

1. **Use an API key.** Email-and-password sign-in ended. [Create a key](#create-an-api-key) and replace `username`
   and `password` with `api_key` in your config file, or set `SYNCFREEDOM_API_KEY`. A key created with **Allow writes**
   in 1.x has Create, Update and Delete.
2. **Remove `sandbox=`.** SyncFreedom chooses the environment by the company.
3. **Stop using tokens directly.** `access_token`, `refresh_token`, `renew()`, `renew_token()`,
   `SyncFreedomAuthClient` and `SyncFreedomOAuth2Session` are gone. Use `SyncFreedomQuickBooks` for every request.
   Using a removed name raises an error that says what replaced it.

Queries, saves and other python-quickbooks calls are unchanged.

## Development

    python -m venv .venv
    .venv/Scripts/python -m pip install -e .   # .venv/bin/python on macOS and Linux
    .venv/Scripts/python -m unittest discover -s tests -t .

The tests run against a fake SyncFreedom proxy. `tests/test_live.py` calls the real one and is skipped unless
`SYNCFREEDOM_LIVE_REALM_ID` and `SYNCFREEDOM_API_KEY` are set; each run uses a few reads.

## Changes in 2.0

- Every QuickBooks request goes through SyncFreedom's proxy at `<SyncFreedom>/qbo/v3`. The package no longer gets,
  holds or renews Intuit tokens.
- API key sign-in only. A username and password raise an error that says how to create a key; the password is never
  sent.
- New errors for SyncFreedom's refusals: `InsufficientCreditsError`, `BudgetReachedError`, `RegulatedIndustryError`
  and `RequestTooLargeError`. `PermissionDeniedError` gains `.missing_permission`, and every error has `.error`.
- Companies show `sandbox` and this month's `reads_this_month`, `included_left` and `paid_reads_this_month`;
  `SyncFreedomQBOConnections` shows `credit_balance`. `qb.connection` fetches them for one client.
- Only reads are retried; writes and batches never are. QuickBooks requests wait up to 130 seconds for an answer.
- SyncFreedom chooses the minor version unless you pass `minorversion=`.
- `SyncFreedomQuickBooks(company_id=...)` sends nothing until the first request.
- Removed: `sandbox=`, `auth_client=`, `qbo_connection_dict=`, `get_token()`, `access_token` and the other token
  fields, `renew()`, `renew_token()`, `SyncFreedomAuthClient`, `SyncFreedomOAuth2Session`, `Environments` and
  `get_current_user()`. No longer depends on `intuit-oauth` or `requests-oauthlib` directly.

## Changes in 1.1

- Works on a fresh install: no longer imports `rauth` or `future`, which python-quickbooks stopped installing.
- API key sign-in, from `api_key=`, an `api_key` entry in your credentials, or `SYNCFREEDOM_API_KEY`.
- The sign-in is found on its own (environment variables, `config.ini`, `~/.syncfreedom.ini`), and the company can be
  chosen by `company_name=` or left out when the account has only one. Two companies with the same name raise
  `AmbiguousCompanyError` instead of picking one.
- Brief outages at SyncFreedom or Intuit are retried, honoring `Retry-After`.
- Clear exceptions instead of `AssertionError`, and a timeout on every request to SyncFreedom.
- `SyncFreedomQuickBooks.from_connection()`, `base_url=` and `SYNCFREEDOM_URL`.
