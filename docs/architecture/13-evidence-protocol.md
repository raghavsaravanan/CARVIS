# 13 — Evidence protocol (roadmap D-13), revision 16.1

- **Status.** **Accepted by the owner on 2026-12-13** within the limits of [ADR-0011](../decisions/0011-evidence-protocol-update-windows.md). This is the accepted text; only its title and this line were changed. The models, prototypes and `design-*.md` files it names are design evidence kept outside the repository.
- **Direction.** On 2026-12-13 the owner approved rewriting this protocol around **controlled update windows**, without accepting D-13. Evidence changes a few times a week, by hand. So V1 does not prove on every answer that two live stores agree. It stops answering, changes the evidence, and starts again.
- **What changed from revision 12.** The log in Qdrant and everything around it is gone (entries, marks, `settle`, acknowledged and lost decisions, the lock, the Qdrant check in each answer). §3 and §4 keep their rules, with two corrections from revision 12's reviews: what is certain is reported before any question, and a step that its procedure does not name blocks. Rights now cover records in every state.
- **Revision 14** corrects revision 13's reviews (Codex 5, Claude 3 blocking; the answer path, the wait and the evaluation held in both). The register now lists every update **before** it goes to the database, so a crash and a restore have the same cure (§6, §7). The end of a right is a decision about the document. `recover` must account for every lost record. §5, §9, §10 and §11 state more exactly what is left.
- **Revision 15** answers revision 14's reviews (Claude approved; Codex 2 blocking). There is no "applied" mark any more: **every** update in the register's list must be in the database before a pin is shown, so nothing that may have been in force can be dropped unseen. §9 to §11 say that a hanging `COMMIT` can enter an unsent answer into the history late.
- **Revision 16** removes the one shortcut that revision 15 left: no update can be taken off the list by name (§6). Both reviewers approved it with no blocking finding. 16.1 applies three nonblocking wording points of that review (§6, §6.2); no rule of the answer path changes.
- **Who implements it.** B7a-2 (schema), B7c (commands, recovery), B7d (scope), B7e (evaluation, release), B7f (activation). Today's serving path is unchanged until B7f.
- **Evidence.** `gate_model.py` executes §3 and §4, `window_model.py` executes §5 to §7 (§10).
- **Base.** Migration `0011_knowledge` (B7a-1), whose records, requirements, rights and scopes are used as they are.

## 1. Terms

| Term | Meaning |
| --- | --- |
| Record | One immutable evidence record: content, its SHA-256 `digest`, and what it requires (B7a-1) |
| Decision | What an update says about one record: `verify`, `reject`, `publish`, `withdraw`, `quarantine` or `reapprove`; or about one document: `end_rights` |
| State of a record | What the latest decision about it says: `verified`, `rejected`, `published`, `quarantined` or `withdrawn` (with a reason). Without a decision it is `pending` |
| Version of a record | How many decisions there are about it. A citation stores record, version and digest (B6a) |
| Update | One row in `brain_updates`, only ever added. Kinds: `open` (answers stop), `apply` (any number of decisions), `recover` (§7) |
| Head | The checksum of an update. It covers the update's whole content and the head of the update before it, so one head stands for the whole history |
| Pin | The head that the running app expects, in its deployment settings (`CARVIS_BRAIN_PIN`), outside the database. No pin: no technical answers |
| Register | One private folder, shared by the operators and backed up, outside the database and outside Git: **the list** of all entry files (§6.2) and all updates in one order, each update with its number, head and file, and whether it is done. An update is written there **before** it goes to the database |
| Done | Every running copy of the app has the update's pin. Only then is it reported as done |

## 2. The idea in five rules

1. **PostgreSQL alone holds the evidence and its states.** Every word and number of an answer comes from it.
2. **The app answers only while the newest head in the database is its pin,** and checks that first and last in the transaction that reads the evidence and records the turn. The history is only ever added to, so equal at both ends means unchanged in between.
3. **Evidence changes only in a window:** `open` stops all technical answers. The database then waits 30 seconds, longer than any answer lives, before it accepts the decisions. The new pin is deployed, and answers start again.
4. **A database that was set back has another head than the pin,** so it answers nothing.
5. **After a restore the history is proven or everything is reviewed.** If the head equals the pin, nothing was lost. Missing updates are applied again from the register, and the heads prove that the result is the same. If that is impossible, every record is quarantined and reviewed again, and every lost one is accounted for.

**The promise to the operator: an update that was reported as done is in effect for every later answer, or nothing is answered.** The one exception is that somebody puts an old pin back together with an old database (§7).

## 3. Reading: which records matter

Input: the conversation's confirmed vehicle snapshot, its workspace, and the resolved question. A question is either a **specification** question (component, operation, property)
or a **procedure** question (component, operation), each with a position of which any part may be unknown. If the kind, the component or (for a specification) the property is missing, the
question is *not understood* and the reply asks for the first one missing.

**Words.** A word or a vehicle attribute's text is mapped to a vocabulary key only by the term list in B7d's code, reviewed in a pull request and the same for every shop (`design-b7a1.md` §4.1).

- A word of the question with no meaning or two meanings is *not understood*.
- A make, model or year in the question that differs from the snapshot is *not understood*, as today's lookup refuses another year. So is a word for another vehicle attribute ("for the CVT") that
  differs from the snapshot's known value, or whose value the snapshot lacks: the reply says to check the vehicle in the app. A question never sets a vehicle attribute.
- A vehicle attribute's text is looked up only among the terms **of that attribute**. Without a meaning there it is **unmapped**: it counts as undetermined, never as a mismatch, because otherwise a spelling
  could silently exclude a conflicting record. Make, model and year are compared exactly, after lowercasing and collapsing spaces and separators.
- Which words may be ignored (polite words) is part of the same reviewed list.

**A question that names no operation** is not guessed. Take the records of its kind, component and (for a specification) property that are not inert, not *Removed* (§4) and not inapplicable here. Exactly one operation among them: that is
the operation. A record that cannot be read counts as one of them. Several: the operation is *not understood*. None: `unsupported`. Warnings do not count, because their operation may be absent.

**Scopes** come from `carvis.brain_scope_ids(workspace)`, never from the client: the global scope and the conversation's shop, or only the synthetic scope (D-20).

**Position is four independent axes:** axle (front, rear), side (left, right), level (upper, lower), depth (inner, outer). Absent in a record means "every value". Absent in a use means "not known".

**A use** is a reason to look at records, with a position:

| Use | Position | Records in it (never an inert one) |
| --- | --- | --- |
| **The question** | What the question says | Every record of the question's kind with the question's subject; every `warning` with the question's component and the same or no operation |
| **One required record** | On each axis: the required record's own value, else that of the record requiring it, else that of the use that record is in | The required record itself; and, if it is a `specification` or `procedure`, its **peers**: every record of the same kind and subject, across all revisions and sources |

**Steps that a procedure does not name.** The use in which a procedure is needed (point 2 below) also holds every `procedure_step` record of the same source revision and the same `procedure_key` that the procedure does not require. Only its vehicle attributes are compared.

1. Start with the question.
2. In each use take the **needed** records: in the question, every *Authorizing* record (§4) that is not inapplicable; in a required record's use, that record if it is *Authorizing*.
3. Each entry a needed record requires opens one use. Repeat until nothing is new. This ends, because a record can only require older records.

The **scope** is every record of every use, without the *Removed* ones that nothing requires: at most 256 distinct records over all parts of a question.

**Whether a record fits a use:**

| Record's constraint on an attribute or axis | Known | `not_applicable` | `unknown`, absent or unmapped |
| --- | --- | --- | --- |
| none | applicable | applicable | applicable |
| a value or range | match ⇒ applicable, else **inapplicable** | **inapplicable** | **undetermined** |

- Vehicle attributes come from the snapshot, axes from the use. One inapplicable ⇒ the record is inapplicable in that use and not in it. Otherwise one undetermined ⇒ undetermined.
- The required record itself is not compared by position, because the reviewed link chose it. Its vehicle attributes are. Not applicable ⇒ it is missing (S7).
- `production_from` and `production_to` are days; the vehicle has only a month. A month wholly inside the range fits, one wholly outside is inapplicable, and one that lies **partly** inside is undetermined. The user cannot supply the day, so it is treated like an unmapped attribute (S8: `unsupported`).

Why per use and not per record: a procedure may need the front and the rear value; neither is compared with the other, but a second source that disagrees with one of them is seen.

## 4. Evaluation

**One class per record.** It depends on one column, the state, so the classes cannot overlap. F1 and F2 cannot arise, because there is no second copy that could be missing or disagree.

| State | Class | Effect |
| --- | --- | --- |
| `pending`, `rejected` | Inert | In no use; not counted |
| `verified` | Unpublished | Never spoken. Blocks only through a contradiction with, or as a requirement of, an *Authorizing* record |
| `published` | Authorizing | May support the answer |
| `quarantined` | Quarantined | `unverified` |
| `withdrawn`, reason `suspect_conflict` | Suspect conflict | `conflict` |
| `withdrawn`, reason `incorrect_extraction`, `superseded` or `rights` | Removed | Has no effect, except that a record requiring it is incomplete |

**Stages, in order. The first that applies ends the evaluation.** There is nothing beside this table, so each input has one outcome. "In some use" means: the record is in that use and the condition holds there.

| Stage | Condition | Outcome |
| --- | --- | --- |
| S0 | No pin; PostgreSQL not readable in time; the newest update is an `open`, or its head is not the pin | `brain_unavailable` |
| S1 | A word or a needed part of the question is not understood | `clarification`, naming it |
| S2 | More than 256 records in the scope | `clarification` ("narrow the component and operation") |
| S3 | Any *Quarantined*; or **any** record, published or not, that its database columns do not exclude from a use and whose content fails the digest check, the Python contract or the existing Python checks. Its fit is not looked at, because it cannot be read. Inert and *Removed* records are not checked | `unverified` |
| S4 | Any *Suspect conflict* | `conflict` |
| S5 | The question's use has no *Authorizing* record of the question's kind | `unsupported` |
| S6 | **Certain conflict.** Among the records that are **applicable**, in the uses that applicable needed records open: some use disagrees, or the part mixes revisions (below) | `conflict` |
| S7 | **Certainly incomplete.** In the same uses, a required record is not **both** *Authorizing* and possibly applicable, whatever its role (step, prerequisite, value, warning), its state or the reason; or a procedure's steps are not exactly 1 to its declared count | `incomplete`; never a partial procedure |
| S8 | **A detail is missing.** An *Authorizing* record is undetermined in some use. Only if there is none: an *Unpublished* record is undetermined, and if it did apply, S6 would hold because of it | `clarification`, or `unsupported` (below) |
| S9 | More than 32 distinct records to cite, over all parts (a turn holds at most 32 references, B6a) | `clarification` |
| S10 | Otherwise | Compile the answer |

- **S6 and S7 come before any question,** because no detail the user could add would change them. After S8 nothing is undetermined that matters, so nothing needs to be checked again.
- **S8 asks only for what the user can supply.** Collect every missing detail of the records the stage is about. The reply names the first that the user can supply: axle, side, level, depth, then the vehicle attributes in the contract's
  order. An **unmapped** attribute, and the day of a production month, cannot be supplied. If only those are left: `unsupported`, reason "this vehicle detail is not covered yet". A position is answered by saying it, a vehicle attribute by completing the vehicle in the app.
- **S6, disagreement:** the existing `evaluate_candidates` rules, unrelaxed, in each use alone, over its *Authorizing* and its applicable *Unpublished* records: different values, units, conditions, warnings or notes; more than one procedure; **or a step that the needed procedure does not name.**
  Every contradiction needs at least one *Authorizing* record: two unpublished records that differ only from each other block nothing.
- **S6, revisions:** over all uses of the part together, an *Authorizing* record and any other of these records that come from one document come from the same revision of it.
- **What is spoken:** only *Authorizing* records: those of the question, its warnings, and every required record, transitively. S7 has then made sure that none of the required ones is missing. A conditional step is still required and its condition is spoken with it.
- **Several parts in one question:** S0, S2, S3, S4 and S9 apply to all parts together, and if one of them applies, its refusal is the whole reply. The other stages apply to each part: a part that refuses is answered by its refusal. Each part is labelled.
- **Numbers.** The compiler puts the linked record's value in each placeholder, so the number that was compared is the number that is heard.
- **The columns that find a record.** Kind, subject, position, vehicle and years are columns that the database derives from the content, and they decide which records are looked at. For every record read they are compared with the content again, and the requirements are taken from the content, not from the table. A difference ⇒ S3.
- **Digest.** The content read is parsed again by the contract and its SHA-256 compared with the digest of the record and of the latest decision about it. A difference ⇒ S3.

## 5. Answering

The question is understood first, outside any database transaction. Then one `READ COMMITTED` transaction as `carvis_app`, the one that records the turn:

| Step | Action | If it fails |
| --- | --- | --- |
| A1 | Start the clock. `BEGIN`; `SET LOCAL` `statement_timeout` 2 s, `lock_timeout` 2 s, `idle_in_transaction_session_timeout` 4 s | `brain_unavailable` |
| A2 | Read the newest update: is it an `apply` or `recover`, and is its head the pin? | `brain_unavailable` |
| A3 | Read the conversation's vehicle and the records with their states; evaluate and compile (§4) | As §4 |
| A4 | Check that the call is still the conversation's active one (03 "Vehicle context rules"); insert the turn and its references (record, version, digest). **Then, as the last statement, A2 again** | No evidence is spoken: the reply is `brain_unavailable`, or none if the call is no longer the active one |
| A5 | `COMMIT` | Failed or unknown ⇒ `brain_unavailable` |
| A6 | At most 5 s since A1, by the monotonic **and** by the wall clock? Send at once | `brain_unavailable` |

**Why no decision can come in between (F3, requirements 5 and 6).**

- *While the answer reads.* Every decision is part of an update, and every update adds a head. The history is only added to, so the pin at A2 and again at A4 means that there was no update in between, and all statements of A3 saw one state. Each statement of a `READ COMMITTED` transaction sees what was committed before it, so A4 really looks again. Records, requirements, sources and vocabulary never change, and a newly loaded record is `pending`, so inert.
- *After the last look.* At A4 there was no `open`. A decision needs an `open` that is already committed, and then waits 30 s inside the database (§6.1). So none can commit until 30 s after A4. PostgreSQL ends a transaction that pauses for 4 s, and A6 refuses after 5 s. So by then the answer was sent, or it never will be.
- *No lock is needed,* so no frozen app can hold up a decision, and no decision can hold up an answer.

**What is left, stated exactly:**

- An answer that passed A4 just before an `open` may still be sent, up to 5 s after A1. At that time no decision has been made yet.
- **After a failover that left the old database running,** copies of the app that are still connected to it can answer without seeing a new `open` or decision, until the API is restarted (§7).
- A process that **freezes after A6's check** and wakes up more than about 25 s later can still send. No check can exclude that, because any check has a moment after it.
- An answer that was sent is not recalled when its evidence is withdrawn later, and the voice provider speaks for seconds after it has the text. The handling accepted on 2026-11-22 stays: history shows "source withdrawn", a withdrawal of safety-critical evidence is an incident, and no later answer may use it.
- An answer that was recorded but not sent is in the history as answered. If the `COMMIT` itself hangs for more than 25 s, that can even be after a later decision. It was not sent, its references name the old versions, and history shows their state of today.

On one primary database this is less than the residual accepted on 2026-11-22, which covered every withdrawal after the final check.

**Refusals** go through the same transaction and are recorded as refused turns. If the transaction cannot run, the reply is `brain_unavailable`.

**Repeats.** Replaying a stored webhook result, "repeat that", or answering from an earlier turn runs the same transaction for the original question. The stored text is sent only if the new evaluation cites the same records, versions and digests **and** compiles the same text. Otherwise the reply is the new refusal, or `unverified` if it would be another answer. A replay adds no turn, but takes the same row locks on the conversation and the call as a new turn, so a vehicle switch cannot come in between. This binds B5d, B7e and B7f.

## 6. Changing evidence: the update window

Operators use commands, with their own database login. A window looks like this:

| Step | Command | What it does | If it stops here |
| --- | --- | --- | --- |
| W0 | `brain prepare` | Before the window: the reviewer or publisher goes through the records. The result is an **update file**: number, head of the update before it, decisions, confirmations. The new head is known now | Nothing has happened |
| W1 | `brain open` | Writes the `open` into the register's list, then adds it to the database. From its commit on, every new answer is `brain_unavailable` | Answers stay off until a window is finished. If it died before the commit: `brain replay` |
| W2 | `brain apply <file>` | Lets the database check the file without adding it, writes the update into the list, then inserts the file's content as one row. The database waits 30 s, checks everything (§6.1), and commits all decisions or none | As W1 |
| W3 | Deploy the new pin (`brain pin` shows it) | Each new copy of the app answers as soon as it runs. Old copies have the old pin and answer nothing | Answers stay off until the deployment works |
| W4 | `brain finish` | The operator confirms, from the host's deployment status, that only copies with the new pin run. Marks the update as **done** and says so | Answers are right; "done" was not reported. Run it again |

- **One rule for every command.** It first compares the register's list with the database. **As long as an update of the list is not in the database, only `check`, `load`, `replay` and `recover` work,** and no pin is shown. It does not matter why it is missing: a command died, or the database was set back. **`brain replay` cures both:** it adds exactly the missing updates, in order (§7). So nobody builds a new history on an old copy. No pin is ever typed by hand.
- **An update leaves the list only through `brain recover`** (§7, step 4), with everything that this demands, because it may have been in force. An update that the database refuses never gets onto the list: `apply` lets the database check the file first.
- **A window with both people.** A reviewer's and a publisher's decisions are two updates: `open`, `apply`, `open`, `apply`, then **one** deployment.
- **To stop all technical answers at once,** for a doubt or an urgent withdrawal: `brain open`, by a reviewer or a publisher. It takes effect at its commit and needs no deployment. Until the new pin is deployed, the stop is only in the database: if the database is set back while the window is open and nobody notices, the old pin fits again (§7). A stop that must survive even that also removes the pin. A window without any change is closed with an empty `apply` and its pin.
- **The result of a `COMMIT` is unknown:** `brain replay` finds the update with this head, or adds it. That is also true if the client died during the wait: the database may have finished alone.
- **What a window costs.** Technical answers are off for 30 s plus one deployment, some minutes in all. Sign-in, Garage, history and conversations without technical answers go on, apart from the short restart of the API. V1 expects a few windows a week, at quiet times.
- **The first update** has number 1 and, as head before, 64 zeros. Until its window is finished there is no pin, so nothing is answered.
- **Two commands at once:** an update names the head before it, and that head can be used once (a unique column). The register's list too accepts one update per number (its file is created exclusively), so the second command fails before it is listed.

### 6.1 What the database enforces

Three append-only tables. `brain_updates`: number, head before, kind, **content** (the exact text of the update file), head, login, time. `brain_decisions`: update, record, version, decision, reason, digest. `brain_ended_documents`: document, update (no foreign key to the document, which a `recover` may have lost). Only the insert trigger of `brain_updates` fills the other two, from the content, so an update is complete or absent. `carvis_app` reads number, kind and head of updates, and the decisions about records it can see. No role that a server uses can write any of them.

**Who may do what.** `NOLOGIN` roles; each person has one login, a member of the roles that person was given (D-17).

| Role | May |
| --- | --- |
| `carvis_reviewer` | `open`; `recover`; `apply` with `verify`, `reject`, `withdraw`, `quarantine`, `reapprove`, `end_rights` |
| `carvis_publisher` | `open`; `apply` with `publish`, `quarantine` |
| `carvis_loader` | No update. It inserts documents, rights, revisions, fragments, records and their requirements, and reads what those inserts refer to (§6.2) |

Only a reviewer withdraws, because some reasons remove a contradiction. The deciding roles can read every record and decision of every scope. The database compares logins, not people: that one person does not hold two logins is an organisational rule. A role counts only if the login has its rights (`USAGE`), so the login that created the role is not a reviewer by that.

| Rule | How |
| --- | --- |
| **The head is right** | The trigger computes it: SHA-256 over the content, which contains the number and the head before. It refuses if these are not those of the newest update. `head before` is unique |
| **The wait cannot be avoided** | An `apply` or `recover` is accepted only if the newest update is an `open` that another, committed transaction added. The trigger first sees that `open` and **then** sleeps 30 s, so no clock is compared and a slow commit of the `open` does not shorten the wait |
| **Only the transitions below** | Checked for each decision against the record's latest one. A record appears at most once in an update, with the digest it has (foreign key on ID and digest) |
| **Who decided** | The database login (`session_user`), set by the database. The role is checked for each decision |
| **Rights** | A document has exactly one rights row, loaded with it; a second one is refused. `verify`, `reapprove` and `publish` need it to allow storing and excerpts |
| **An ended right stays ended** | `end_rights` names a document, also one without any record. The trigger notes the document as ended and gives each of its records the state `withdrawn` with the reason `rights`. From then on every decision about a record of that document is refused, also about one that is loaded later or at the same moment. There is no way back: a new permission is a new document |
| **A recovery is complete** | A `recover` names every record there is, no more and no less, and every document whose right has ended according to the register. The trigger locks the table of records against inserts, compares, notes the ended documents, and quarantines the rest |
| **Nothing is changed or removed** | UPDATE, DELETE and TRUNCATE are refused for every role, the owner included |

| Decision | From | To | Also required |
| --- | --- | --- | --- |
| `verify` | `pending`, `rejected` | `verified` | The reviewer names the digest; confirms the source, and that the prose states no count, size or limit outside a placeholder; nothing is `unresolved`; the Python contract passes. The command shows every `warning` on the same component that the record does not require, and every step of a procedure's revision that the procedure does not name |
| `reject` | `pending`, `quarantined` | `rejected` | |
| `publish` | `verified` | `published` | The publisher's login made none of the records' latest reviews. After the update, everything that a published procedure or warning requires is published |
| `withdraw` | `verified`, `published`, `quarantined`, `withdrawn` | `withdrawn` | Exactly one of `suspect_conflict`, `incorrect_extraction`, `superseded`. No other decision has a reason |
| `end_rights` (a document) | every state of its records | `withdrawn`, reason `rights` | |
| `quarantine` | `verified`, `published` | `quarantined` | |
| `reapprove` | `quarantined`, `withdrawn` | `verified` | As `verify`, again. A new `publish` is needed before it is spoken |
| (`recover`) | every state | `quarantined`; `withdrawn` for `rights` where the right has ended | §7 |

- Row security is forced on the tables' owner too. The triggers' checks must see every record, so their owner gets its own read policy (B7a-2).
- What the database cannot check: the register, the pin, the reviewer's confirmations (it requires that they are recorded), and the Python contract, which `prepare` runs and every answer runs again.
- **A correction** is a new record, and `superseded` for the old one, in one update.
- `brain check` computes every digest, every decision and the whole chain of heads again from the rows, and compares them with the register. It changes nothing.

### 6.2 How evidence gets in

Ingestion (B7b) does not write to the database. It writes an **entry file**: the new document, rights, revision, fragment and record rows, **with the IDs they will have**. A record added by hand takes the same way. `brain load` first lets the database check the file without adding it, as `apply` does, then stores the file and its SHA-256 in the register, then inserts exactly its rows in one transaction, as `carvis_loader`. It needs no window, because `pending` records have no effect.

- **Loading a file again** inserts what is missing and leaves what is there. A row that is there with other content is refused.
- A file of a document whose right has ended is marked in the register and refused. Only `replay` still loads it, because the list ends the right again right after.
- That a row came from a registered file is the command's rule, not the database's.

## 7. Restores and recovery

| What happened | What the app does | What ends it |
| --- | --- | --- |
| A deployment failed, a command died, a window was left open | Nothing is answered | Finish the window (§6) |
| The database was set back, or is another copy | Its newest head is not the pin: nothing is answered | Below |
| The database failed over and lost no update | The head is the pin: it answers | Nothing. Run `brain check`, and restart the API before the next window (below) |

**After every restore, known or suspected:**

1. **Remove the pin before the restore** (today's rule "quarantine before any restore"; §9). Run no other command meanwhile. Make sure that the old database is shut off.
2. **`brain check`** compares the register's list with the database. **Every update of the list is there:** nothing was lost, and **no evidence is reviewed again.** Finish the window if the last update is an `open`; otherwise deploy the pin of the last update. Entry files that are missing are loaded again.
3. **Updates are missing:** **`brain replay`** adds exactly the missing entry files and updates, in the order of the list, each by a person with the role it needs, where possible the one who made it. It is `open` and `apply` with the old content, so the heads must come out the same, and that proves that everything is back, stops included. Then as step 2.
4. **An update cannot be applied again** (a file is missing, a load is refused): restore a better copy, or **`brain recover`** by a reviewer, with the pin removed. It is an update like any other, with its own `open`.
   - *Every record that is there* becomes `quarantined`, or stays withdrawn where the right has ended. Each one blocks the questions it fits until a reviewer has reapproved, rejected or withdrawn it, with what the lost updates said about it shown beside it. Then the publisher publishes, and the new pin is deployed.
   - *Every record that is not there,* but that an update of the list names, must be accounted for: it is entered again from its source, or the reviewer gives it up by ID with a reason. This is the same power as `withdraw`: a person decides that it no longer counts, and it is never lost silently.
   - The content of the `recover` holds everything that was given up, with the reasons, and the ended documents, also those that are no longer there. The list keeps the old updates and marks them as given up with this `recover`. They no longer count for the rule in §6, and the next window works as always.
5. **Update files that the lost part needs are missing as well,** so nobody can say what they decided: `brain recover` refuses, and answers stay off. The register is restored from its own backup. If that is impossible too, the owner decides what happens; V1 has no command for it.

If only the register is lost, and the pin is a head in the database's history, the register is written again from the database, which holds the content of every update and entry.

**Why the head is enough.** It covers every decision there ever was, with its records, digests and reasons. The rows it refers to must exist (foreign keys) and have these digests. A lost record without a decision was `pending` and had no effect. A lost scope or workspace must be created again with its old ID before the load (B7b's workspace file); otherwise the load fails, and that is step 4.

**After a failover the old database may still run** with copies of the app connected to it. They hold a valid pin, so they could answer without seeing a new update. "Done" is not reported while they run (W4), so the promise of §2 holds. They would also go on answering after a new `open`. So the API is restarted before the first window after a failover.

**What software does not detect:**

| Event | Why it is accepted |
| --- | --- |
| An old pin is deployed by hand **together with** an old database | It takes two separate wrong actions. The commands show a pin only after the register's check. The residual in 07 and ADR-0006, where it needed only both restores |
| The database is set back **silently** during a window, before the new pin is deployed | The old pin fits again, and answers resume without the stop or the decisions of that window. The next command finds it (§6), because the list has them. It takes a restore that nobody knows of while the window is open. For a stop that stays for longer, remove the pin as well |
| The register is lost **and** the database is set back | The app answers nothing. Step 5 |
| Someone with full database rights changes rows with the triggers off | `brain check` finds changed content, decisions and heads if the pin or register is right. An answer finds changed content and changed lookup columns only in the records it reads |

## 8. Acceptance cases

They replace cases 1 to 12 of 07 where those name a projection, a generation or a tombstone (§9). Real PostgreSQL; each asserts what the user hears. "A" is an *Authorizing*, applicable record that answers the question.

| # | Case | Outcome | Package |
| --- | --- | --- | --- |
| 1 | Every state and reason of one record that answers, and of one that contradicts A | As §4; exactly one outcome | B7e |
| 2 | A contradicting record that is `verified`: applicable, undetermined, inapplicable (F1, F3) | `conflict`; `clarification`; answered | B7e |
| 3 | `suspect_conflict` and `quarantined`: undetermined, then inapplicable (F2) | `conflict`, `unverified`; answered | B7e |
| 3a | A and an applicable record contradict each other; a third is limited to a trim, and the vehicle's trim is unknown, then unmapped. The same with a step that is certainly missing | `conflict` twice; `incomplete` twice | B7e |
| 4 | (a copy on the only primary) An `open` commits before A2, between two reads of A3, between A3 and A4, between A4 and A5, after A6 | Refused three times; delivered twice | B7e |
| 5 | An answer pauses after A4 for 5 s, and after A5 for 6 s; its `COMMIT` hangs for 35 s while a window withdraws its evidence | Not delivered; the last one is in the history as answered, with the old versions, shown as withdrawn | B7e |
| 6 | An answer is stopped at every step while a whole window runs past it (with the wait shortened in the test) | Never delivered after the decision, except when stopped after A6's check | B7e |
| 7 | `apply` without an `open`; in the transaction of its `open`; after an `open` that is not committed; twice on one `open`, at the same time; with a wrong number, a wrong head, changed content; measured from the visible `open` to the commit | Refused, refused, refused, one refused, refused; at least 30 s | B7a-2 |
| 8 | No pin; a pin of another history; the pin of an `open`; the pin before and after the newest | `brain_unavailable` each time | B7e |
| 9 | Every command is killed at every step, then `replay`; also after a `COMMIT` whose result is unknown; **killed between its commit and its answer, and then the database is restored to before it** | No update twice; "done" only at W4; answers off or right, never wrong. In the last case `check` shows the missing stop or withdrawal and no pin, until `replay` | B7c |
| 10 | The database set back by one, two and all updates, before and after "done", also in the middle of a window | `brain_unavailable` with the newest pin; every command but `check`, `load`, `replay` and `recover` refuses while an update of the list is missing | B7c |
| 10a | A `brain open` alone, and a withdrawal that is applied and deployed but not finished; then a restore to before it, known and unknown to the operators | `check` names it and shows no pin; after `replay` the stop, and the withdrawal, are in force again. Unknown: the old pin answers until the next command, which refuses (§7) | B7c |
| 11 | After 10: `replay`, also over an earlier `recover` and a document that was loaded and ended after the backup; killed at each step and run again; then an ordinary window | The same heads, versions and states; answers resume without a review; the window works | B7c |
| 12 | After 10: an entry file, an update file or the workspace is missing; then `recover`; by the publisher; with one record left out, also of another shop; while a load is under way; with a lost published record that nobody accounted for; with a missing update file; then an ordinary window | `replay` stops there; every record `quarantined` but those with an ended right; refused; refused; the load is included or waits; refused; refused; the window works | B7a-2, B7c |
| 13 | Each decision from each state by the reviewer, the publisher, the loader, a login with no role, `carvis_app` and `carvis_worker`; by `INSERT`, `COPY` and `MERGE`; a direct insert into `brain_decisions` | Only as the tables in §6.1; refused | B7a-2 |
| 14 | `publish` by the login that reviewed; `withdraw` without a reason, with each of the three, with another; a reason on another decision; the login that created the roles, without being given one | Refused; refused, accepted, refused; refused | B7a-2 |
| 15 | A second rights row; `verify` of a source that does not allow excerpts; `end_rights` with records in every state, with none, and while a load of that document is under way; then every decision about each record, and about one loaded afterwards, also after a restore with `replay`, and with `recover` when the `end_rights` itself is among the lost updates | Refused; refused; accepted; refused every time | B7a-2, B7c |
| 15a | A procedure whose required value is published already, is published in the same update, is not published | accepted, accepted, refused | B7a-2 |
| 16 | An entry file loaded twice; after its rows were partly lost; with one row changed; a load killed at each step | No change; the same IDs and digests; refused; nothing inserted and the file still registered | B7b |
| 17 | 256 and 257 records in the scope; 300 `pending` and 300 `superseded` ones beside A | answered; `clarification`; answered | B7d |
| 18 | A procedure whose required record of each role is in turn `pending`, `rejected`, `verified`, withdrawn for each reason that does not block, inapplicable, undetermined; a step and a value of two revisions; a wrong declared step count, a step number twice or missing | `incomplete` each time, but `clarification` for a published one that is undetermined; `conflict`; `incomplete` | B7e |
| 18a | A second record of one step, that the procedure does not name: `published`, `verified`, `suspect_conflict`, `quarantined`, `rejected`, `superseded`; for another trim | `conflict` three times; `unverified`; answered three times | B7e |
| 19 | A procedure requires S1; another record gives another value for the same subject: `published`, `verified`, `suspect_conflict`, `quarantined` | `conflict` three times; `unverified` | B7e |
| 20 | A procedure requires S at `front` and S at `rear`, with different values; then a peer disagrees at `rear` only | answered; `conflict` | B7d |
| 21 | No axle in the question and records for `front` and for all positions that disagree; then each axle | `clarification`; `conflict` for front; answered for rear | B7d |
| 22 | The vehicle's trim is unknown, unmapped, and known but different, with a contradicting record limited to a trim | `clarification`; `unsupported`; answered | B7d |
| 23 | "Automatic" typed as a trim; "for the CVT" on a manual car and on one without a transmission; another make, model or year | unmapped; `clarification` for the others | B7d |
| 24 | No operation in the question: the records have two, one, none; one more exists only on a `superseded` record, on one for another trim, on an undetermined one | `clarification`, answered, `unsupported`; answered, answered, `clarification` | B7d |
| 25 | A record valid to 2015-06-15; a vehicle of 2015-05, 2015-06 and 2015-07; the same for the start of a range | answered; `unsupported`; not used | B7d |
| 26 | An applicable warning; one for the other axle | spoken; not spoken | B7e |
| 27 | 32 and 33 records to cite; two parts sharing records; two parts, one not understood and one with a quarantined record | answered; `clarification`; shared ones cited once; `unverified` alone | B7e |
| 28 | The call is superseded before A4 | Nothing delivered | B7e |
| 29 | A stored answer is repeated after its evidence was withdrawn, after a contradicting record was verified, and after the compiler's text changed; the vehicle is switched meanwhile | The refusal, or `unverified`; never the stored text | B5d, B7e |
| 30 | A row's content, one of its lookup columns (the record is still read), or one row of its requirements is altered by a superuser with the triggers off; a record no longer passes the contract: published, and only `verified` but contradicting A. A decision is altered | `unverified` each time; `brain check` names each | B7c, B7e |
| 31 | Another shop's records, and the synthetic partition's, in every state | This shop's answer is unchanged | B7e |
| 32 | Equal values with different units, conditions, warnings or notes | `conflict` | B7e |
| 33 | The random worlds of `gate_model.py`, through the product's evaluation | The model's outcome for each | B7e |

Each check of §4 to §7 is also switched off once, and the suite must fail. The existing gates stay as they are: the spoken-output checks (D-14), the label of synthetic evidence in speech, display and history (D-20), rights (D-8) and tenant isolation.

**Outside behaviour relied on:** PostgreSQL 16: `READ COMMITTED` gives each statement a new view, also in a `VOLATILE` trigger; `idle_in_transaction_session_timeout`; unique indexes make a second writer wait and then fail (cases 4 to 7). Render: a deployment ends the old copies of the app after the new ones are healthy; W4 looks instead of assuming it, and B10 checks it on staging. The app reads and writes one primary database, never a replica.

## 9. What this changes in the accepted text

`07-brain.md`, ADR-0006, ADR-0010, 03, 04, 05, 09 and 10 are updated after the owner accepts. **The owner accepts each of these changes by name:**

| Accepted text | This design |
| --- | --- |
| Requirement 1: one read-only snapshot | Several statements in the transaction that also records the turn. Equal heads at both ends give the same consistency |
| Requirement 2, completeness of the projection in both directions; the per-record rule "in **both** stores"; serving points, the projection loop, alias swaps, two-phase activation; F1's case "published, but no point" | There is no second copy of the evidence in V1, so nothing to compare |
| Requirement 4: the control collection unreadable ⇒ `brain_unavailable` | The same for a missing or different pin. Qdrant is not needed for a technical answer |
| Requirement 5: a decision committed **or started** between reading and release causes one rerun | None can be committed there. An `open` in that time refuses at A4. One after A4 does not stop the answer, which is sent within 5 s, at least 25 s before any decision. No rerun |
| Requirement 6: a last read of every tombstone; its residual is every withdrawal after it | The head is read last. The residual is only a process that freezes after its last check, and copies on an old database after a failover, for decisions of every kind (§5, §7). An answer that is **not sent** can enter the history late if its `COMMIT` hangs (§5) |
| F3 | Closed by the wait, apart from these two |
| Tombstones, the control record `{intent_seq, committed_seq, generation_epoch}`, the mismatch table, reconciliation, `system_meta` | Replaced by head and pin |
| A withdrawal blocks at once, also if PostgreSQL then fails, and the second store keeps it through a restore of PostgreSQL | `brain open` blocks everything at once. The withdrawal itself counts from its commit. The register keeps both through a restore. **But if the database is set back silently before the new pin is deployed, the app does not notice** (§7) |
| `CARVIS_BRAIN_MODE=quarantine` | No pin |
| Restore safety: every record without a proven history is reviewed again | The same. Register and heads prove the whole history, so in most restores nothing has to be reviewed. If records are lost for good, a reviewer gives up each one by name; if the history itself cannot be known, answers stay off |
| The two-store residual of 07 and ADR-0006 | An old pin together with an old database (§7) |
| "An external append-only record can be added later" (07, ADR-0006) | This is it, now: the register and the pin |
| ADR-0006 and ADR-0010: Qdrant as projection | After V1, together with discovery. It may then only propose a subject (requirement 8), so it adds nothing to this protocol |
| Audit event for leaving quarantine; `reviewer_user_id`, `platform_roles`, `/internal` and the operators' second sign-in factor in 03, 04, 10 | The update itself, with the login; database roles and commands. There is no second factor at the database: each person has an own credential, and the operator logins are limited to known addresses where the host allows it |
| 03, B7a-1: `source_rights` is a log, and the highest row counts | One row per document. A changed permission is a new document, an ended one `end_rights`. B7a-2 refuses a second row |
| Applicability is a property of a record; position is one field; aliases are records | Per use; four axes; one reviewed list in code |
| Requirement 3: a missing vehicle detail asks for `clarification` | Yes, while the user can supply something that matters. Otherwise `unsupported`, or the refusal that is certain anyway (an unpublished required record is always `incomplete`) |
| 04 rule 5: global plus the caller's workspaces | Global plus the conversation's workspace (B7a-1) |
| 10: a replayed webhook returns the stored response | Only after a new evaluation confirms it (§5) |

Apart from that row, requirement 3 stays as it is, and so do 7, 8, 9 and 10, without the words about projection and tombstones. For the source removal package: whether the voice provider's model may receive an excerpt is a right of its own (`allow_external_model`), to be checked before the first real source.

## 10. What the evidence covers

| File | Explores | Result |
| --- | --- | --- |
| `gate_model.py` | §3 and §4 on 1,600,000 small random worlds: several records of one fact, requirements, unnamed steps, warnings, revisions, every class, two axes, one vehicle attribute that is known, unknown or unmapped, questions with and without an operation | No property is violated: one outcome whatever the order; no useless or repeated question; a certain refusal is never hidden by a question; removed and inapplicable records have no effect; unpublished records never conflict only with each other; every answer agrees with a separately written definition of what may be spoken. Each of 17 rules, switched off, breaks a property |
| `window_model.py` | Every order of the steps of two answers, updates (first into the list, then into the database), deployments, `finish`, `replay`, `recover`; a stop between any two steps; restores, and failovers that leave the old database alive. `python window_model.py 4 2 2`: one update in force, up to three more, two restores: 992,862 states | On the one primary, no answer is **released** after a decision it did not read; none mixes two states; none, on any copy, is recorded from a database that lacks an update reported as done; no pin is deployed while an update of the list is missing; there is always a way back to service without a restore or a review. The frozen process of §5 does occur: that is the residual. Each of 9 rules, switched off, breaks a property |

**Not covered:** units, conditions and notes (one value stands for all); dates; several vehicle attributes or parts at once; S0 to S2 and S9; the digest and contract checks, and the count of steps; real times (the models assume that 30 s is longer than an answer lives and that its `COMMIT` is one step, so they say nothing about the late history entry of §5); everything the database enforces; a missing file. In the model, files are always there and one person has all roles. Those rest on the argument above and on §8.

## 11. Points the owner accepts with this protocol

1. **Changing evidence stops all technical answers for some minutes,** for every shop: 30 seconds and one deployment. Everything else goes on.
2. **An answer that is already on its way when a window opens is delivered.** It is sent within 5 seconds, before any decision is made. Only a process that freezes in the moment after its last check could send later, and that cannot be excluded. An answer that was recorded but not sent stands in the history as answered. If the database hangs at that moment, it can even be entered after a later decision; it then shows the old versions and that the source is withdrawn. What was spoken is not recalled.
3. **This replaces requirement 2 and the tombstones, and rewords requirements 1, 4, 5 and 6, F1, F3 and the restore section of 07** (§9).
4. **One copy of the evidence, and Qdrant is not asked.** Someone with full rights on the database could hide a contradicting record. `brain check` finds it, a single answer may not.
5. **The register must be kept safe and backed up,** in one place outside the database. If it is lost together with a restore that lost updates, technical answers stay off, and V1 has no command to get out of that. If single records are lost for good, a reviewer gives up each by name.
6. **Two things are not detected:** an old pin together with an old database; and a database that is set back silently while a window is open, however long that is. Then that stop, or that withdrawal, is not in force until the next command finds it (§7). The rules: pins only from the command; remove the pin before any restore, and for a stop that stays longer than a window.
7. **After a failover that leaves the old database running,** copies of the app connected to it go on answering, also after a new stop, until the API is restarted. The rule: restart it before the next window (§7).
8. **Rights.** When a permission ends, a person records it, and that is final: a new or changed permission means a new document. Erasing the stored text is the source removal package, required before the first real source.
9. **Vehicle details count only through the reviewed list.** Where the detail matters and is not on it, CARVIS says it is not covered yet. The same when a value changes within the month the car was built.
10. **Operators work with database logins and commands,** without a second sign-in factor. One person has one login; the database cannot see that two logins belong to one person.
11. **A procedure with more than 32 citations cannot be answered** in V1.

## 12. Addendum: source removal (2026-12-18, not yet reviewed by the owner)

The accepted text above is unchanged. Source removal (`0018_source_removal`, [07](07-brain.md)) adds, without changing a
rule of §3 to §7:

- **§6.1.** The insert into `brain_ended_documents` erases the document's text in the same transaction. "Nothing is changed"
  now has that one exception; the guard admits nothing else, and DELETE and TRUNCATE stay refused.
- **§6.2.** `brain erase` deletes an ended document's entry files from the register once no backup can need them
  (`CARVIS_BACKUP_DAYS` plus one day). A file that is gone counts as accounted for: `replay`, `check` and `recover` do not
  ask for it, and an erased record is checked against its erased form.
- **§7.** `replay` after a restore loads an ended document's file while the register still has it, and the end of the right
  erases it again. The last paragraph ("the register is written again from the database") no longer holds for an ended
  document: its text is gone from both.
- **For the owner:** a quarantined or suspect record **of the ended document itself** becomes `withdrawn` at `end_rights`
  (the accepted §6.1 table), so it no longer blocks; its erased requirements and applicability still make records of
  other documents that require it `incomplete`. If such a record should keep blocking after the end, that is a change of
  §4, not made here.
