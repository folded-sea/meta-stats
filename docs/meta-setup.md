# Set up Meta access from scratch

English | [简体中文](meta-setup.zh-CN.md)

meta-stats reads your Facebook Page and Instagram data through the Meta Graph API. You need: a Meta app, a token with five read permissions, and your Page ID. This page goes through it step by step. Each step links to Meta's own documentation. Steps marked **Not verified** could not be checked against an official Meta page when this was written; Meta changes its screens often, so trust what you see over this text.

Official pages checked on 2026-12-19.

## 1. Before you start

- A Facebook Page that you manage, in a business portfolio (Meta Business Suite) where you are an admin.
  Docs: [Create a business portfolio](https://www.facebook.com/business/help/1710077379203657).
- For Instagram data: an Instagram **professional** account (business or creator) connected to that Page. Meta's Instagram Platform requires professional accounts connected to a Facebook Page for this kind of access.
  Docs: [Instagram Platform overview](https://developers.facebook.com/docs/instagram-platform/overview/); how to connect it in Business Suite: [Connect an Instagram account](https://www.facebook.com/business/help/620548115562686) (**Not verified**: screen steps).

## 2. Create a Meta app

1. Go to the app creation page on Meta for Developers (you need a developer account): enter an app name and contact email, choose a use case, connect your business portfolio, review requirements, then **Go to dashboard**.
   Docs: [Create an App with Meta](https://developers.facebook.com/docs/development/create-an-app/), [App types](https://developers.facebook.com/docs/development/create-an-app/app-dashboard/app-types/).
   **Not verified**: which use case to pick. Choose the one that covers Page and Instagram insights, or **Other** if none fits.
2. Keep the app in development mode; meta-stats only reads data you own.
   **Not verified**: whether your use case needs App Review for these permissions in development mode.
3. Turn on **Require App Secret** (App Dashboard, Advanced settings, Security). meta-stats signs every call with `appsecret_proof`, so nothing breaks.
   Docs: [Advanced settings](https://developers.facebook.com/documentation/development/create-an-app/app-dashboard/advanced-settings), [Securing Graph API requests](https://developers.facebook.com/docs/graph-api/securing-requests).
4. Note the **App ID** and **App Secret**; they go into `META_APP_ID` and `META_APP_SECRET`.
   Docs: [App Dashboard](https://developers.facebook.com/docs/development/create-an-app/app-dashboard/) (the App ID is shown in the dashboard toolbar). **Not verified**: the exact place of the App Secret (usually App settings, Basic).

## 3. Create a system user and give it access

A system user is a non-person account in your business portfolio. Use a regular system user, not an admin one: it can only reach the assets you give it.
Docs: [System users overview](https://developers.facebook.com/docs/business-management-apis/system-users/overview).

1. In Business settings, add a system user (role: regular / employee).
   Docs: [Add system users to your business portfolio](https://www.facebook.com/business/help/503306463479099). **Not verified**: screen steps.
2. Assign it your **Page** and your **Instagram account** with the smallest access that includes insights, and assign it your **app**.
   Docs: [Assign business assets](https://www.facebook.com/business/help/2169003770027706). **Not verified**: the names of the access levels on screen.

## 4. Generate the token

1. In Business settings, open the system user and generate a token for your app. Meta's docs confirm this can be done in the Business Manager UI.
   Docs: [Install apps and generate tokens](https://developers.facebook.com/docs/business-management-apis/system-users/install-apps-and-generate-tokens). **Not verified**: screen steps.
2. Tick exactly these permissions:

   | Permission | What Meta says it allows |
   | --- | --- |
   | `pages_show_list` | access the list of Pages a person manages |
   | `pages_read_engagement` | read content posted by the Page, and Page metadata and insights |
   | `read_insights` | read Insights data for Pages the person owns |
   | `instagram_basic` | read an Instagram account's profile info and media |
   | `instagram_manage_insights` | read insights for the Instagram account linked to a Page |

   Docs: [Permissions reference](https://developers.facebook.com/docs/permissions). If a metric later fails with a permission error, the error message names the missing permission.
3. Choose the expiry. Meta offers a token that never expires or one that expires after 60 days, and recommends expiring tokens. meta-stats renews an expiring token by itself after 30 days and writes the new one back to `config.env`.
   Docs: [Install apps and generate tokens](https://developers.facebook.com/docs/business-management-apis/system-users/install-apps-and-generate-tokens) (expiry and refresh).
4. Put the token in `META_TOKEN`, and the current UTC time in `META_TOKEN_REFRESHED_AT`, for example `2026-12-19T00:00:00Z`.

If you cannot pick your app for the system user (Meta lists access-level requirements in the system user docs above), use a Page token instead:

1. Get a user access token for your app with the five permissions (Graph API Explorer works), then exchange it for a long-lived one (about 60 days).
   Docs: [Access token guide for Pages](https://developers.facebook.com/docs/pages/access-tokens/). **Not verified**: the exact exchange call; Meta documents it on its long-lived token page.
2. Call `GET /{your-user-id}/accounts` with that token. Each Page in the answer has an `access_token`; that is the Page token for `META_TOKEN`.
   Docs: [Access token guide for Pages](https://developers.facebook.com/docs/pages/access-tokens/).

## 5. Find your Page ID

Put the numeric ID of your Facebook Page into `FB_PAGE_ID`. The `/accounts` answer above lists each Page's `id`.
**Not verified**: where the Page ID is shown in the Facebook or Business Suite screens.

`IG_USER_ID` can stay empty: meta-stats reads it from the Page (`instagram_business_account`).

## 6. Check it

```bash
sudoedit /etc/meta-stats/config.env
sudo -u metastats /opt/meta-stats/.venv/bin/meta-stats --check-token
```

`--check-token` asks Meta's `debug_token` endpoint and prints whether the token is valid, its type, when it expires, when data access expires, and its permissions. It warns when the token is invalid, or when it or its data access expires within 14 days.
Docs: [debug_token](https://developers.facebook.com/docs/graph-api/reference/debug_token).

Then run one collection: `sudo -u metastats /opt/meta-stats/.venv/bin/meta-stats --once`.
