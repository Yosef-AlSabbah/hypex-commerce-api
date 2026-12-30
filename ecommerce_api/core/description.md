The backend of an online marketplace: catalogue, cart, orders, payments, shipping, accounts and chat.

## Format of the responses

Every successful response has the same format. The **data** is what the operations below describe:

```json
{"success": true, "message": "Success", "data": {}}
```

Errors have a status code from 400 on, and `errors` contains the messages by field where that helps:

```json
{"success": false, "message": "Validation failed", "errors": {"quantity": ["A valid integer is required."]}}
```

Responses with the status 204 or 205 have no body.

## Signing in

Get a pair of tokens from `POST /auth/token/create/`, or with a one-time code from `POST /auth/verify-otp/`.
Send the access token with every request, and get a new one from `POST /auth/token/refresh/` before it expires:

```
Authorization: Bearer <access token>
```

On this page, press **Authorize** and enter the access token.

Visitors can fill a cart without an account. It belongs to the session, so clients have to keep the cookie.

## Lists

Lists are split into pages. `page` selects one and `page_size` its size, up to 100. `meta.pagination` contains
the number of results and the addresses of the next and previous page.

## Orders that are safe to repeat

Send an `Idempotency-Key` header with a new random value for every checkout. If the answer gets lost, repeat the
request with the same key: you get the same order, not a second one.

## Limits

Too many requests are answered with the status 429. The `Retry-After` header says how many seconds to wait.

## WebSockets

OpenAPI cannot describe them. Send the access token as the second subprotocol, after `bearer`:

| Address | Messages |
| --- | --- |
| `/ws/search/` | Send `{"query": "lam"}`, receive `{"results": ["Lamp"]}` |
| `/ws/chat/room/<product_id>/` | The chat between a buyer and the seller of a product |
