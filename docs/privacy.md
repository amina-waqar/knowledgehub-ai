# Personal data in logs

Logs contain people: email addresses, IP addresses, usernames. This page says what the application does about
that, and what it does not.

## What is done

1. **Secrets** (passwords, tokens, keys, cookies, connection strings) are masked when a file is uploaded
   (`log_parsing.redact_text`) and the original is not stored. This is unchanged.
2. **Emails, IP addresses and usernames** are replaced by short tags such as `<ip:3fa91c>` wherever log text
   leaves storage for a screen, a model or an answer (`pseudonyms.py`):
   - investigation evidence, representative messages, observations, explanations;
   - the grouped "recurring problems" list;
   - the question, incident text, evidence and logs sent to a model, and the model's answer.
3. The tag is `HMAC-SHA256(key, kind | value)` truncated to 6 hex characters, where the key is derived from the
   server secret (or `PSEUDONYM_KEY`) **and the workspace id**. So:
   - one address is one tag throughout a workspace, which keeps the diagnostic relationship ("the same client
     made all these failing requests");
   - the same address has a different tag in another workspace, so tags cannot link people across workspaces;
   - the tag cannot be turned back into the value without the server secret, and six characters mean different
     values can share a tag, so it is not an identifier.
4. The application's own logs never contain log text, questions, answers, usernames, addresses or passwords:
   they record sizes and timings. Tests check a failed sign-in and a failed sign-up.
5. Turn it off with `MASK_PERSONAL_DATA=false` (for example to debug the masking itself).

## What is not done

- **Stored data is not changed.** Uploaded text is stored with secrets masked but with emails, addresses and
  usernames intact. Text stored before this change is not rewritten, and nothing here claims historical data is
  sanitised. Deleting a file removes its entries.
- **The raw entry table in the log explorer shows stored text.** It is the owner's own upload in a private
  workspace, and the explorer is the place to see the actual line. Masking it would make the original
  unreadable. If a workspace is shared with people who should not see addresses, this needs a per-role setting.
- **Detection is pattern-based.** It catches emails, IPv4, IPv6 in full or compressed form, and usernames given
  as `user=`, `username:`, `login=`, `account=`, `principal=` or "for user X". It misses a name written in
  free text ("Alice called"), identifiers in unusual shapes, and addresses split across fields. A version number
  such as `1.2.3.4` has the shape of an address and is masked.
- Runbook text is not masked (it is the team's own documentation, not log data).
- The web server's own access log (uvicorn) records client addresses, and a reverse proxy records more. That is
  infrastructure, outside this process.
- Masking at the model boundary lowers what a hosted model would learn; the default model is local, so nothing
  leaves the machine unless a hosted provider is configured.
