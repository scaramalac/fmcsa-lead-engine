# MODULE ABUSE — Platform abuse & spam-relay resistance

| Sub-check | Status | Evidence |
|---|---|---|
| Free-trial spammer / open relay | PASS (fixed) | item-1 closeout: inbound form no longer sends anything until operator enrolls; was a genuine relay, now closed. Rate limited 5/hr/IP + honeypot + input scrubbing |
| Malicious recipient poisoning data | PASS | lead-controlled fields escaped in outbound MIME (item 3), XSS in reply viewer blocked (escaping tests), classifier bounded to per-lead effect |
| Random internet sender → connected mailboxes | PASS | IMAP replies only change state via thread-matched or exact/plus-normalized sender; spoofed-mail state changes bounded; OOO can't cancel sequences |
| Staff/admin tooling abuse | N/A | no staff tools exist; single operator |
| SMS abuse | PASS | SNS SMS alerts bounded: dedupe + per-IP caps mean repeat submissions can't re-alert (round 6-followup verified) |
| Storage abuse via form | PASS | field caps enforced (name 120, message 2000 chars), control chars stripped |
