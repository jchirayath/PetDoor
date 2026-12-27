// wire_auth.h — the signatures on the log-server channel, and what a reply may
// carry, with no WiFi attached.
//
// Lifted out of wifi_logger.cpp so that the one piece of the remote-control
// path that decides whether to OBEY can be tested against the real server
// rather than against a second copy of itself. tests/server/test_e2e.py has the
// log server sign a reply carrying `door open`, then hands it to this code
// (built on the host by tests/sim) and checks the verdict. Before, the firmware
// and the server each held their own idea of the signed material, and the only
// test of whether the two agreed was a door that did or did not open.
//
// The wire format, both directions, HMAC-SHA256 under LOG_SHARED_KEY, lower-case
// hex:
//
//   upload   signed over  ts "\n" body                  X-PetDoor-Signature
//   reply    signed over  ts "\n" nonce "\n" body       X-PetDoor-Signature
//
// The nonce is fresh per upload and burned after one reply, which is what stops
// a recorded `door open` being replayed over plain HTTP. See wifi_logger.cpp.
//
// Nothing here prints, allocates a queue, or touches the radio. wifi_logger.cpp
// still owns all of that and says why a reply was ignored; this file only
// decides.

#pragma once

#include <Arduino.h>

#include "config.h"

namespace WireAuth {

// HMAC-SHA256 of  timestamp "\n" body  under `key`, lower-case hex. Empty if
// the hash is unavailable, which callers treat as "cannot sign".
String signBody(const String &body, const char *key, const String &timestamp);

// What to make of the server's reply to an upload. Every value but RV_TRUSTED
// means "do not obey"; they are distinct only so the console can say which.
enum ReplyVerdict : uint8_t {
  RV_TRUSTED = 0,
  RV_NO_REQUEST,     // no nonce outstanding: nothing asked for this reply
  RV_NO_KEY,         // no shared key, so nothing can be verified
  RV_PLAIN_ACK,      // unsigned JSON or empty — the ordinary "nothing queued"
  RV_UNSIGNED_ORDERS,// unsigned, and NOT the ordinary ack: something sent orders
  RV_MALFORMED,      // a signature of the wrong length
  RV_BAD_SIGNATURE,  // the right shape and the wrong value
  RV_NO_HASH,        // the HMAC could not be computed at all
};

// `nonce` is the value sent with the upload this reply answers, or "" when no
// upload is outstanding.
ReplyVerdict judgeReply(const String &body, const String &timestamp,
                        const String &signature, const char *nonce, const char *key);

// Splits a trusted reply into command lines: trimmed, blank lines and `#`
// comments skipped. A line of `maxLen` or more is DROPPED rather than
// truncated — a truncated `macs` list is a different list. Each kept line is
// handed to `sink`, which returns false if it could not take it (a full queue);
// that counts as dropped too.
void splitCommands(const String &body, size_t maxLen,
                   bool (*sink)(const char *line, void *ctx), void *ctx,
                   int &queued, int &dropped);

}  // namespace WireAuth
