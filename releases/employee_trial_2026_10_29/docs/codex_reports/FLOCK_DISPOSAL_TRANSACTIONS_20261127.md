# Explicit Flock Disposal transactions

Base: PR #52 head `97c72d3` (not merged when fetched). Branch:
`codex-flock-disposal-transactions-20261127`. No Snowflake calls, DDL, deployment,
business-data changes, or real-data additions.

## Commit 1: explicit Disposal entry

- `Disposal` is an ordinary positive whole-number activity type with an explicit
  lifecycle write-through. Count/Removal current-quantity code is unchanged;
  Delivery/Sale remain activity-only. Reports still filter observations to Count
  and Delivery; Disposal quantity is never a counting observation.
- Both selectors use `legacy_disposal_choices(repo)`: the existing Account read,
  Disposal Plant role, sorted organization names. There is no invented plant/method
  classification, status restriction, or hard-coded list of business names.
  Both selectors allow blank or Other, with server checks of 255/100 characters.
- NOTES is plain staff text. The transaction CREATE revision AFTER_DATA contains
  `_DISPOSAL` with transaction ID, plant and method. Its mandatory audit DETAILS
  contains the same structured `disposal` object. No new columns.
- The existing continuity transaction and lock cover the transaction CREATE,
  Flock field revision, END event and mandatory audit rows. Failed stages roll
  back together; an unconfirmed save never shows overall success and directs staff
  to retry the same request or review history. The existing disposal-entry module
  supplies form request handling and failure reporting. Retries verify the stored
  payload and plant/method, then return the original receipt without another END.
- Birds Disposed is the sum of all stored Disposal quantities. A legacy total on
  FLOCK without Disposal transactions is not added. Latest TRANSACTION_DATE,
  then CREATED_AT determines plant/method and date; unknown or conflicting order
  is rejected instead of guessed. Existing active END is superseded. Bird Count,
  Status and Facility are not changed. All writes retain existing revision/audit
  paths; END is also audited in the owning transaction.
- Ordinary Disposal edit/delete is blocked at the page and repository guard,
  including a notes-only edit. Record Review & History remains the review entry
  point; no general edit/void workflow for a Disposal row is introduced here.
- Per owner confirmation, Daily Flock & Quota and Migration Import reject Disposal
  with: "Disposal entries cannot be imported; create them on Flock Transactions".
  A mixed Daily upload containing a Disposal is rejected as a whole; it cannot
  silently commit only its other rows. Existing Count/Delivery/Removal/Sale-only
  imports are unchanged. Migration choice
  recognition is updated, with explicit rejection after normalization. Controlled
  Count/Delivery supplements intentionally retain their narrower source scope.
- Synthetic activity generation intentionally retains its four original types;
  it must not create an inferred Disposal lifecycle or change existing fixtures.

The future-END restriction is retained in this first commit, for the separately
reviewable scheduled-disposal change in commit 2.

## Open business questions

1. Should Disposal Plant and Disposal Method eventually use separate lookup lists?
   Until confirmed, both use Disposal Plant Accounts.
2. Should Status change after disposal? This change never changes it automatically.
3. Should Birds Disposed sum multiple Disposals? This implements the requested
   sum, without carrying forward a legacy total that has no underlying entries.

## Deployment (operator steps; not executed)

After reviewing the complete three-commit PR, use the tested release directory:

```powershell
Set-Location 'C:\Users\Egg Farmers\Desktop\efns\efns-prototype\.local\flock-disposal-transactions-20261127-worktree\releases\employee_trial_2026_10_29'
snow streamlit deploy efns_dev --connection efns-company --replace
```

`efns-company` is the repo-documented connection name; use the established local
connection if named differently. Deploy only this release's `snowflake.yml` bundle,
not the root prototype. No schema migration or data backfill is required. Reopen
the app and verify Disposal entry, retry, scheduled as-of behavior, read-only Flock
fields, a current Count/Removal, and unchanged Delivery/Sale activity behavior.

## Commit 2: scheduled disposal

END alone now allows a future business time. The old Flock disposal helper's
future-date check is removed; Record History's date picker accepts a future END
and resets a future date when switching back to Move. MOVE and INITIAL_POSITION
still reject future times. No as-of/report formula changed: a future END is not
active in position history before its effective time, and daily reports include
the Flock before its disposal date and exclude it from that date onward.

Remaining restrictions (scanned, not removed): required valid dates and positive
whole Disposal quantity; plant/method lengths; existing Flock and authenticated
actor/request; valid active supersession target; strictly chronological events
relative to other active movements; no movement after an unsuperseded END;
confirmed original/destination and same-Account Facility for MOVE/INITIAL_POSITION;
ordinary-edit lifecycle guard; Flock creation/correction date checks against Hatch
and Placement dates; unsupported clearing of an END; and the unchanged Halifax
today-only rule for applying Count/Removal. Imports reject Disposal explicitly.

A later-dated Disposal supersedes a scheduled END. An earlier backdated entry
does not move the maximum Disposal date earlier; it retains the requested latest
Transaction Date/Created On ordering. Correcting/removing a mistaken existing
Disposal row needs a separately reviewed correction workflow; it is not enabled.

## Commit 3: changing values leave the Flock edit form

Existing Flocks show Bird Count, Birds Disposed, Disposal Date, Disposal Plant and
Disposal Method as read-only text, with the requested Flock Transactions caption.
The edit payload excludes all five fields, and obsolete form capture mappings are
pruned so a pre-deployment browser session cannot re-inject an old widget value.
Create keeps its initial Bird Count input and has no actual disposal inputs.
Estimated Disposal Date remains editable; it is a separate planning field.

The old save_flock_edit path is removed. The same disposal-entry module remains
in use for transaction request receipts and unconfirmed-save reporting. Facility
movement guards, Status, other editable fields, correction reasons, revision and
audit paths, initial-position and initial-Delivery logic are retained. Historical
import/controlled repair workflows are not converted into manual transactions.

Rejected import originals and RAW review retention remain unchanged; the Disposal
block prevents CORE business writes, including valid siblings in a mixed upload.

An ordinary Count/Delivery/Removal/Sale cannot be retagged as Disposal: that would
bypass metadata and END synchronization. Its edit dropdown excludes Disposal and
the service rejects conversion; other supported type corrections are unchanged.
