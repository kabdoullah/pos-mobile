# Backend Error Messages Mapping

All backend errors follow this response format:

```json
{
  "detail": "Error message (always in English)",
  "code": "ERROR_CODE",
  "field": "field_name_or_null"
}
```

Map these `code` + `detail` combinations to French UI messages on the frontend.

## Exception Types & HTTP Status Codes

| Code | HTTP | Description |
|------|------|-------------|
| `NOT_FOUND` | 404 | Resource does not exist |
| `UNAUTHORIZED` | 401 | JWT missing, invalid, or expired |
| `FORBIDDEN` | 403 | User lacks permission |
| `CONFLICT` | 409 | Conflict during upsert/sync (duplicate or state mismatch) |
| `VALIDATION_ERROR` | 422 | Business logic validation failed (not Pydantic) |
| `APP_ERROR` | 400 | Generic error (rare) |

---

## All Error Messages by Module

### Auth Module (`/api/v1/auth/*`)

#### Register (`POST /api/v1/auth/register`)

| Error | Code | Field | Notes |
|-------|------|-------|-------|
| `This email is already registered.` | `CONFLICT` | `email` | User tried to register with existing email |

#### Login (`POST /api/v1/auth/login`)

| Error | Code | Field | Notes |
|-------|------|-------|-------|
| `Invalid email or password.` | `UNAUTHORIZED` | — | Email not found OR password wrong. Intentionally vague. |
| `Account is disabled.` | `UNAUTHORIZED` | — | User account `is_active = false` |
| `Only the store owner can enroll a device.` | `DEVICE_ENROLLMENT_FORBIDDEN` | — | 403. `device` sent by an account that is not the store owner (ADR-0019) |

#### Refresh Token (`POST /api/v1/auth/refresh`)

| Error | Code | Field | Notes |
|-------|------|-------|-------|
| `Invalid or expired refresh token.` | `UNAUTHORIZED` | — | Refresh token missing, malformed, or past expiry |
| `User not found or disabled.` | `UNAUTHORIZED` | — | User deleted or deactivated after token creation |
| — | `LEGACY_REFRESH_EXPIRED` | — | 401. Past `LEGACY_REFRESH_UNTIL`: log in again (with `device`) |

#### Device refresh (`POST /api/v1/auth/device/refresh`)

| Error | Code | Field | Notes |
|-------|------|-------|-------|
| `Invalid device refresh.` | `UNAUTHORIZED` | — | 401. Unknown or malformed secret. Device NOT revoked |
| — | `DEVICE_REVOKED` | — | 401. Device revoked (owner, reuse, password reset, inactivity, unenroll). Also returned by every protected route |

#### Step-up (`POST /api/v1/auth/step-up`) and step-up protected routes

| Error | Code | Field | Notes |
|-------|------|-------|-------|
| `Invalid password.` | `FORBIDDEN` | — | 403. Wrong password (403, not 401: no token refresh) |
| — | `STEP_UP_REQUIRED` | — | 403. `X-Step-Up-Token` missing, expired, or from another account/device. `POST /members/me/pin/initialize`: same code when neither it nor `X-First-Pin-Token` is valid → drop the stored token, ask for the password |

#### Reset Password (`POST /api/v1/auth/reset-password`)

| Error | Code | Field | Notes |
|-------|------|-------|-------|
| `Invalid or expired token.` | `VALIDATION_ERROR` | — | Reset token missing, malformed, expired, or already used |

---

### Jeton d'appareil seul (phase 7b)

| Error | Code | Field | Notes |
|-------|------|-------|-------|
| `Sign in with your PIN to do this.` | `OPERATOR_SESSION_REQUIRED` | — | 403, `details.permission`. Store with active employees, request made with the device token alone (no PIN session, no fresh password login). Open the profile picker / PIN screen; never log out |

### Gestion des employés (`/api/v1/members`, phase 7)

| Error | Code | Field | Notes |
|-------|------|-------|-------|
| `Set the owner's PIN before adding employees.` | `OWNER_PIN_MIGRATION_REQUIRED` | — | 409. Owner has no 6-digit PIN yet: send to `POST /members/me/pin/initialize` |
| `Update the app on every device before adding employees.` | `DEVICES_OUTDATED` | — | 409, `details.outdated_devices`. An active device runs an app older than `MEMBERS_MIN_APP_BUILD`: update it, or revoke it in « Appareils » |
| `An active member already has this name.` | `MEMBER_NAME_TAKEN` | `display_name` | 409. Case-insensitive, among active members (also on reactivation) |
| `The owner cannot be changed here.` | `OWNER_NOT_EDITABLE` | — | 403. The owner's name follows the account profile |
| — | `PLAN_REQUIRED` | — | 403. Business plan required to add, rename, change the role of, or reactivate an employee (disabling stays allowed) |
| `Member not found.` | `NOT_FOUND` | — | 404. Unknown member or another store's |

### Permissions (toutes les routes métier, ADR-0021)

| Error | Code | Field | Notes |
|-------|------|-------|-------|
| `You do not have permission to do this.` | `PERMISSION_DENIED` | — | 403, `details.permission` (e.g. `sales.view_all`). The member's role does not grant it. Reload `GET /members/me` (permissions may have changed); never log out |

---

### Auteur des opérations (ventes, retours, caisse, synchro — phase 6)

| Error | Code | Field | Notes |
|-------|------|-------|-------|
| `The operation was not created on this device.` | `DEVICE_MISMATCH` | `author.device_id` | 403. Not this device nor an earlier enrollment of the same installation. In a sync batch: `rejected`, `error_code: device_mismatch` |
| `The author is not a member of this store.` | `MEMBER_NOT_IN_STORE` | `author.member_id` | 403. Sync: `rejected`, `member_not_in_store` |
| `The author is disabled.` | `MEMBER_DISABLED` | `author.member_id` | 403. Author disabled AND the device already knew it (operation `device_seq` > first contact seen with the new roster version, §9.4). Logged as `attribution_anomaly`. Sync: `rejected`, `member_disabled`. Before the device knew: accepted as `offline_window` |
| `The operation was created after the device knew it was revoked.` | `AUTHOR_DEVICE_REVOKED` | `author.device_id` | 403. Recovery of the queue of a revoked device (re-enrolled installation): operation with `device_seq` > the sequence sent when the device learned its revocation. Logged as `attribution_anomaly`. Sync: `rejected`, `author_device_revoked`. Not to be confused with `DEVICE_REVOKED` (401, the request's own device) |
| `The author never signed in online on this device.` | `AUTHOR_NOT_SEEN_ON_DEVICE` | `author.member_id` | 403. The author never opened an online session (`/auth/operator`, `/auth/activate`) on this installation; the owner who enrolled the device is always accepted. Sync: `rejected`, `author_not_seen_on_device` |
| `You do not have permission to do this.` | `PERMISSION_DENIED` | — | 403 when the AUTHOR's role lacks the permission. Sync: `rejected`, `permission_denied` |
| `Update the app to record operations in a store with employees.` | `UPGRADE_REQUIRED` | — | 426. Operation without `author` in a store with several active members: the whole sync batch fails. Ask for an app update |

Device events (`POST /sync/activity`, phase 9) are rejected with the same author codes, plus:

| `error_code` | Meaning |
|---|---|
| `member_not_in_store` | `details.from_member_id` or `details.to_member_id` is not a member of this store |
| `cash_session_not_found` | `cash_handover_skipped` cites a cash session the server does not have: push the cash session opening first |

A `rejected` operation is final: move it to « Opérations refusées », never resend it.

---

### PIN et sessions d'opérateur (`/api/v1/auth/operator`, `/auth/activate`, `/members/*`, ADR-0020)

| Error | Code | Field | Notes |
|-------|------|-------|-------|
| `Invalid PIN.` | `PIN_INVALID` | — | 403. Wrong PIN, or unknown/disabled member. `details.retry_after_seconds` when a wait starts |
| `PIN temporarily locked. Try again later.` | `PIN_LOCKED` | — | 429, `Retry-After` header and `details.retry_after_seconds` |
| `PIN blocked. It must be reset.` | `PIN_BLOCKED` | — | 403 after 10 failures. Employee: owner resets; owner: `PUT /members/me/pin` with step-up |
| `This member has no PIN yet.` | `PIN_NOT_SET` | — | 403. Owner: initialize; employee: activation code |
| `PIN already set.` | `PIN_ALREADY_SET` | — | 409, `POST /members/me/pin/initialize` |
| `PIN too weak.` | `PIN_TOO_WEAK` | `pin` | 422, `details.reason`: `repeated`, `sequence`, `pattern`, `common`, `predictable_date` |
| `Invalid or expired activation code.` | `ACTIVATION_INVALID` | — | 403. Wrong, expired, used, or erased after 5 failures |
| `Operator session expired. Enter the PIN again.` | `OPERATOR_SESSION_EXPIRED` | — | 401 on any protected route, 12 h after the PIN. Do not refresh: ask the PIN |

---

### Devices Module (`/api/v1/devices*`)

| Error | Code | Field | Notes |
|-------|------|-------|-------|
| `Close the cash session open on this device first.` | `CASH_SESSION_OPEN` | — | 409, `POST /devices/me/unenroll` |
| `This request does not come from an enrolled device.` | `VALIDATION_ERROR` | — | 422, `POST /devices/me/unenroll` with a legacy token |
| `Device not found.` | `NOT_FOUND` | — | 404, `POST /devices/{id}/revoke` |

---

### Catalog Module (`/api/v1/products/*`)

#### Get Product (`GET /api/v1/products/{product_id}`)

| Error | Code | Field | Notes |
|-------|------|-------|-------|
| `Product not found.` | `NOT_FOUND` | — | Product ID does not exist OR is soft-deleted |

#### Get by Barcode (`GET /api/v1/products/barcode/{barcode}`)

| Error | Code | Field | Notes |
|-------|------|-------|-------|
| `Product not found.` | `NOT_FOUND` | — | Barcode does not exist OR product is soft-deleted |

#### Create Product (`POST /api/v1/products`)

| Error | Code | Field | Notes |
|-------|------|-------|-------|
| `A product with this barcode already exists.` | `CONFLICT` | `barcode` | Barcode uniqueness violation (within store) |

#### Update Product (`PATCH /api/v1/products/{product_id}`)

| Error | Code | Field | Notes |
|-------|------|-------|-------|
| `Product not found.` | `NOT_FOUND` | — | Product ID does not exist OR is soft-deleted |
| `A product with this barcode already exists.` | `CONFLICT` | `barcode` | New barcode conflicts with existing product |

#### Delete Product (`DELETE /api/v1/products/{product_id}`)

| Error | Code | Field | Notes |
|-------|------|-------|-------|
| `Product not found.` | `NOT_FOUND` | — | Product ID does not exist OR already soft-deleted |

---

### Sales Module (`/api/v1/sales/*`)

#### Get Sale (`GET /api/v1/sales/{sale_id}`)

| Error | Code | Field | Notes |
|-------|------|-------|-------|
| `Sale not found.` | `NOT_FOUND` | — | Sale ID does not exist |

#### Create Sale (`POST /api/v1/sales`)

| Error | Code | Field | Notes |
|-------|------|-------|-------|
| `Product not found.` | `NOT_FOUND` | — | One or more sale items reference missing products |

---

### Stores Module (`/api/v1/stores*`)

#### Get Store (`GET /api/v1/stores`)

| Error | Code | Field | Notes |
|-------|------|-------|-------|
| `Store not found.` | `NOT_FOUND` | — | User has no store (shouldn't happen post-registration) |

#### Create Store (`POST /api/v1/stores`)

| Error | Code | Field | Notes |
|-------|------|-------|-------|
| `A store already exists for this user.` | `CONFLICT` | `owner_id` | User can only have one store |

#### Update Store (`PATCH /api/v1/stores`)

| Error | Code | Field | Notes |
|-------|------|-------|-------|
| `Store not found.` | `NOT_FOUND` | — | User has no store |

---

### Sync Module (`/api/v1/sync/*`)

#### Sync Changes (`GET /api/v1/sync/changes`)

| Error | Code | Field | Notes |
|-------|------|-------|-------|
| `since must be timezone-aware` | `VALIDATION_ERROR` | — | `since` query param is not a valid timezone-aware ISO datetime |

---

## Pydantic Validation Errors (422)

When request body/query params fail Pydantic validation, FastAPI returns a `422 Unprocessable Entity` with this structure:

```json
{
  "detail": [
    {
      "type": "string_type",
      "loc": ["body", "email"],
      "msg": "Input should be a valid string",
      "input": 123
    }
  ]
}
```

**Common Pydantic errors:**
- `string_type` — field expected string
- `string_too_short` — string length < min_length
- `email_invalid` — invalid email format
- `int_parsing` — int conversion failed
- `missing` — required field missing

**Frontend mapping:** Provide generic UI messages for all Pydantic errors (form validation feedback), e.g.:
- "Invalid input format"
- "Field is required"
- "Invalid email address"

---

## Authentication Errors

**Missing JWT:** No `Authorization: Bearer <token>` header on protected endpoints

```json
{
  "detail": "Not authenticated",
  "code": "UNAUTHORIZED",
  "field": null
}
```

**Expired/Invalid JWT:** Malformed or past-expiry token

```json
{
  "detail": "Invalid credentials",
  "code": "UNAUTHORIZED",
  "field": null
}
```

---

## Summary for i18n Keys

Suggested French mapping structure:

```json
{
  "errors": {
    "conflict": {
      "email_already_registered": "Cet email est déjà enregistré",
      "store_exists": "Une boutique existe déjà pour cet utilisateur",
      "barcode_duplicate": "Un produit avec ce code-barres existe déjà"
    },
    "unauthorized": {
      "invalid_credentials": "Email ou mot de passe incorrect",
      "account_disabled": "Le compte est désactivé",
      "invalid_refresh_token": "Le token de rafraîchissement est invalide ou expiré",
      "user_not_found_disabled": "Utilisateur introuvable ou désactivé"
    },
    "not_found": {
      "product_not_found": "Produit introuvable",
      "sale_not_found": "Vente introuvable",
      "store_not_found": "Boutique introuvable"
    },
    "validation": {
      "invalid_token": "Le token est invalide ou expiré",
      "since_must_be_timezone_aware": "La date 'since' doit être au format ISO avec fuseau horaire"
    }
  }
}
```
