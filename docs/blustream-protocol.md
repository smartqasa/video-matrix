# Blustream C88CS

The [C88CS specifications](https://www.blustream-us.com/8x8-hdbaset-matrix-c88cs)
describe eight HDMI inputs and eight independently routed HDBaseT zones.
The local HDMI output mirrors zone 1. The [command list](https://www.blustream-us.com/Attachment/DownloadFile?downloadId=624)
and [manual, pages 19–21](https://www.blustream-us.com/Attachment/DownloadFile?downloadId=1174#page=19)
describe the TCP control interface.

## Observed on firmware V1.5.0

- The device accepted plain ASCII over TCP port 23. Each connection began with
  `Please Input Your Command :` and a CRLF. No login or Telnet negotiation was
  required. The driver opens a new connection for each request.
- Sending `OUTSTA` with a carriage return returned the chassis model, firmware,
  power and output table between lines of 64 equals signs. The driver waits for
  the closing line before publishing a snapshot. Time and frame sizes are bounded.
- `Output` identifies the zone. `FromIn` gives the selected input even with no
  connected display. Both are two-digit, one-based IDs. Only a complete set of
  eight valid rows is accepted. Power is the chassis state. Output enable,
  receiver power and HDMI connection are separate fields.
- The [test capture](../tests/fixtures/c88cs_outsta.txt) includes the greeting.
  Line endings and trailing spaces were normalized. No labels appeared in the
  routing table. HA uses numbered names and optional input overrides.
- A local Home Assistant test instance completed the manual setup flow, created eight media players, refreshed all routes and unloaded.
  This check used the physical matrix without changing its configuration.

## Switching

A request such as `OUT08FR02` followed by a carriage return selects input 2
on output 8. The driver rejects output 00 because it would affect every zone.
Only a fresh full status read confirms the switch. The coordinator serializes
commands, retries status reads and never repeats a write automatically.

The Home Assistant test instance called `media_player.select_source` on
output 8, moved it from input 1 to input 2 and restored input 1. The first
reply was `[SUCCESS]Set output 08 connect from input 02.` followed by CRLF.
Each switch was confirmed on the first status read. Additional reads confirmed
the requested route and the complete original routing table after restoration.
The other seven routes were unchanged. The driver checks the reply against
both IDs before the usual readback. An unexpected reply triggers reconciliation.

No connected video was observed. Physical picture, external control changes
and standby behavior still need verification.
