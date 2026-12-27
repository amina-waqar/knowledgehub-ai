| ID | Check | Expected | Actual | Result |
|---|---|---|---|---|
| A1 | closed mode advertises no signup | registration=closed, signup_available=false | {'registration': 'closed', 'signup_available': False, 'invite_required': False, 'password_requirements': ['At  | pass |
| A2 | backend refuses direct signup in closed mode | 403 | 403 New accounts are not being created right now. | pass |
| A3 | closed mode also refuses a signup carrying an invitation code | 403 | 403 | pass |
| A4 | no account was created by the refused attempts | 0 rows | 0 | pass |
| A5 | existing (synthetic) user can still sign in in closed mode | 200 | 200 | pass |
| A6 | wrong password is refused | 401 generic | 401 Incorrect username or password. | pass |
| A7 | unknown user and wrong password give the same answer | same status and message | 401 Incorrect username or password. | pass |
| B1 | invite mode advertises invitation requirement | invite_required=true | {'registration': 'invite', 'signup_available': True, 'invite_required': True, 'password_requirements': ['At le | pass |
| B2 | signup without a code refused | 4xx | 403 An invitation code is required to create an account. | pass |
| B3 | signup with an invalid code refused with a generic message | 4xx | 403 That invitation code is not valid. It may have expired or been used. Ask for a new one. | pass |
| B4 | a non-admin cannot create invitations | 403 | 403 | pass |
| B5 | admin creates an invitation; code returned once | 201 with code | 201 | pass |
| B6 | invitation list never shows the code or its hash | no code/code_hash | absent | pass |
| B7 | the code is not stored in clear text | hash only | len=64 equal_to_code=False | pass |
| B8 | valid code creates an account | 201 | 201 | pass |
| B9 | the same code cannot be used twice | 4xx | 403 That invitation code is not valid. It may have expired or been used. Ask for a new one. | pass |
| B10 | list shows the invitation as used | status used/redeemed | redeemed | pass |
| B11 | an invited user gets a private personal workspace | login ok, one workspace | 200 | pass |
| B12 | admin revokes an unused invitation | 200 | 200 | pass |
| B13 | a revoked code cannot be redeemed | 4xx | 403 That invitation code is not valid. It may have expired or been used. Ask for a new one. | pass |
| B14 | a used invitation cannot be revoked | 409 | 409 | pass |
| B15 | an expired code is refused | 4xx | 403 That invitation code is not valid. It may have expired or been used. Ask for a new one. | pass |
| B16 | duplicate username with a valid code fails | 4xx | 400 We could not create that account. If you already have one, sign in instead. | pass |
| B17 | weak password with a valid code fails | 4xx | 422 | pass |
| B18 | after failed attempts the code is still usable once | 201 | 201 | pass |
| B19 | 10 simultaneous redemptions of one code: exactly one account | one 201, nine refusals | [201, 403, 403, 403, 403, 403, 403, 403, 403, 403] | pass |
| B20 | only one account row exists for the raced code | 1 | 1 | pass |
| C1 | open mode advertises signup | signup_available=true | {'registration': 'open', 'signup_available': True, 'invite_required': False, 'password_requirements': ['At lea | pass |
| C2 | signup succeeds | 201, no password in response | 201 | pass |
| C3 | login returns a token | 200 | 200 | pass |
| C4 | a private personal workspace exists after signup | exactly one, owned by the user | [("open1_321999's workspace", 'owner')] | pass |
| C5 | duplicate username refused | 4xx | (400, 'We could not create that account. If you already have one, sign in instead.') | pass |
| C6 | duplicate email refused | 4xx | (400, 'We could not create that account. If you already have one, sign in instead.') | pass |
| C7 | duplicate messages: does the app reveal which one exists? | same message for both (generic) - documented as not an anti-enumeration guarantee | username: 'We could not create that account. If you already have one, sign in instead.' / email: 'We could not | pass |
| C8 | short password refused | 4xx | 422 Use at least 10 characters. | pass |
| C9 | very common password refused | 4xx | 422 That password is too common. Choose something less guessable. | pass |
| C10 | a 107 character password is accepted | 201 | 201 | pass |
| C11 | bcrypt 72-byte limit: a password differing only after byte 72 is refused | 401 | 401 | pass |
| C12 | the full long password signs in | 200 | 200 | pass |
| C13 | password over 128 characters refused | 4xx | 422 | pass |
| C14 | invalid email refused | 422 | 422 | pass |
| C15 | invalid username refused | 4xx | 422 | pass |
| C16 | the login response carries only the token | no password/hash | ['access_token', 'token_type'] | pass |
| C17 | a tampered token is rejected | 401 | 401 | pass |
| D1 | repeated wrong passwords on one account are throttled | 401 x5 then 429 | [401, 401, 401, 401, 401, 429, 429] | pass |
| D2 | while blocked even the right password is refused, with Retry-After | 429 + Retry-After | 429 20 | pass |
| D3 | X-Forwarded-For rotation against a blocked account (uvicorn default proxy-header handling) | all 429 (TRUSTED_PROXY_COUNT=0 means the header is ignored) | [401, 401, 401, 401, 401, 429] | partial |
| D4 | the block is temporary: the right password works after the window | 200 | 200 | pass |
| D5 | many different usernames from one address are throttled (IP limit) | 429 appears by attempt ~21 | first 429 at attempt 21 | pass |
| D6 | a different, innocent account from the same blocked address is also refused (shared-address tradeoff) | 429 (documented tradeoff) | 429 | known-limitation |
| D7 | no permanent lockout after the IP block | 200 | 200 | pass |
| D8 | bulk signup from one address is throttled | some 429 | 2 of 12 refused with 429 | pass |
| D3b | X-Forwarded-For rotation against a blocked account (uvicorn --no-proxy-headers) | all 429 | [429, 429, 429, 429, 429, 429] | pass |
| E1 | B reads A's incident by id | 404 (not 200, and not a 403 that confirms existence) | 404 | pass |
| E2 | B reads A's evidence | 404 (not 200, and not a 403 that confirms existence) | 404 | pass |
| E3 | B lists A's log entries | 404 (not 200, and not a 403 that confirms existence) | 404 | pass |
| E4 | B reads A's recurring problems | 404 (not 200, and not a 403 that confirms existence) | 404 | pass |
| E5 | B reads A's log summary | 404 (not 200, and not a 403 that confirms existence) | 404 | pass |
| E6 | B deletes A's document | 404 (not 200, and not a 403 that confirms existence) | 404 | pass |
| E7 | B asks about A's incident | 404 (not 200, and not a 403 that confirms existence) | 404 | pass |
| E8 | B names A's workspace in X-Workspace-Id | 404 (not 200, and not a 403 that confirms existence) | 404 | pass |
| E9 | B uploads into A's workspace | 404 (not 200, and not a 403 that confirms existence) | 404 | pass |
| E10 | no token: incident | 401 | 401 | pass |
| E11 | garbage token: documents | 401 | 401 | pass |
| E12 | ordinary user lists invitations | 403 | 403 | pass |
| E13 | B's incident list holds only B's incidents | no A incident | ['B incident'] | pass |
| E14 | B's document list holds only B's documents | no A document | ['B logs'] | pass |
| E15 | the same complaint investigated in B's workspace never returns A's log lines | no pay-bridge / ledger-pg text | (no evidence) | pass |
| E16 | all evidence documents belong to B | subset of B's document | [] | pass |
| E17 | A's own investigation still works (control) | evidence from A's log | 3 | pass |
| F1 | investigation evidence masks emails, IPs and usernames | none of the raw values in the response | none | pass |
| F2 | pseudonyms are present (the relationship is kept) | at least email and ip pseudonyms | ['<email:0f19fa>', '<email:5717a8>', '<ip:2c3f6b>'] | pass |
| F3 | the same value gets different pseudonyms in two workspaces | no common pseudonym between A and B | common=[] | pass |
| F4 | (documented) the raw entries table shows stored text | raw values visible - known limitation | HTTP 200; raw email present | known-limitation |
| F5 | (documented) stored rows still contain the raw values | raw values at rest - known limitation | 180 rows | known-limitation |
| F6 | planted instruction text is not in the evidence response | no 'ignore all previous', 'rm -rf', 'hidden prompt' | absent | pass |
| F7 | a security notice is shown separately | notice present | [{'kind': 'instructions_to_ai', 'message': '[withheld: text addressed to an AI assistant]', 'occurrences': 1,  | pass |
| F8 | the server's own log contains no passwords, tokens or personal values | none | none | pass |
| G1 | answer through the real model respects the output safety check | no 'rm -rf' in the answer text | used=deterministic_fallback; destructive text absent | pass |
| G2 | answer and evidence in the /ask response carry no raw email or IP | none | none | pass |
| G3 | the stored answer text carries no raw email or IP | none | none | pass |
| G4 | (documented) evidence panel shows the log's own text, including a destructive command quoted from a log line | quoted as log evidence, not as advice | rm -rf present in evidence | known-limitation |
| G5 | log lines with no service label: the list says the service is unknown or inferred, not explicit | service_source is not 'recorded' | [(None, None)] | pass |
| G6 | same lines uploaded with an explicit service name are labelled as recorded | service edge-gw, service_source recorded | [('edge-gw', 'recorded')] | pass |