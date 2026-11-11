// test_wire.cpp — whether the door obeys a reply: wire_auth.cpp.
//
// The one piece of the remote-control path that decides between "a command
// from the server" and "something on the path pretending to be it". Uploads
// are plain HTTP by design, so this check is all that stands between a
// recorded `door open` and a door that opens on replay.
//
// tests/server/test_e2e.py runs the cross-language half — the real server
// signing, this code verifying. This file pins the verdicts on their own.

#include <mbedtls/md.h>

#include "../../petdoor/wire_auth.h"
#include "check.h"

static String hmac(const char *key, const std::string &msgAfterTs, const char *ts) {
  return WireAuth::signBody(String(msgAfterTs), key, String(ts));
}

TEST(sign_body_frames_the_timestamp_exactly_as_the_server_does) {
  // signBody() hashes  ts "\n" body.  The expected value is Python's, which is
  // what the server uses:
  //   python3 -c 'import hmac,hashlib;print(hmac.new(b"Jefe",
  //     b"what do ya\nwant for nothing?",hashlib.sha256).hexdigest())'
  const String got = hmac("Jefe", "want for nothing?", "what do ya");
  check(std::string(got.c_str()) ==
            "3172aa11c3b638a05d32b6f86b0173837fc43fbcbd7a76f27193f7161305a41e",
        "signBody(body, key, ts) == HMAC-SHA256(key, ts + '\\n' + body), lower-case hex");
}

TEST(rfc_4231_case_2_exactly) {
  // Through the shim's mbedTLS calls directly, so the hash is checked against
  // the published value with no framing at all.
  mbedtls_md_context_t ctx;
  mbedtls_md_init(&ctx);
  mbedtls_md_setup(&ctx, mbedtls_md_info_from_type(MBEDTLS_MD_SHA256), 1);
  mbedtls_md_hmac_starts(&ctx, reinterpret_cast<const unsigned char *>("Jefe"), 4);
  const char *data = "what do ya want for nothing?";
  mbedtls_md_hmac_update(&ctx, reinterpret_cast<const unsigned char *>(data), strlen(data));
  unsigned char out[32];
  mbedtls_md_hmac_finish(&ctx, out);
  char hex[65];
  for (int i = 0; i < 32; i++) snprintf(hex + 2 * i, 3, "%02x", out[i]);
  check(std::string(hex) == "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843",
        "HMAC-SHA256('Jefe', 'what do ya want for nothing?') is RFC 4231's value");
}

TEST(rfc_4231_case_6_long_key) {
  // A key longer than the block is hashed first — the path a long shared key takes.
  unsigned char key[131];
  memset(key, 0xaa, sizeof key);
  mbedtls_md_context_t ctx;
  mbedtls_md_init(&ctx);
  mbedtls_md_setup(&ctx, mbedtls_md_info_from_type(MBEDTLS_MD_SHA256), 1);
  mbedtls_md_hmac_starts(&ctx, key, sizeof key);
  const char *data = "Test Using Larger Than Block-Size Key - Hash Key First";
  mbedtls_md_hmac_update(&ctx, reinterpret_cast<const unsigned char *>(data), strlen(data));
  unsigned char out[32];
  mbedtls_md_hmac_finish(&ctx, out);
  char hex[65];
  for (int i = 0; i < 32; i++) snprintf(hex + 2 * i, 3, "%02x", out[i]);
  check(std::string(hex) == "60e431591ee0b67f0d8a26aacbf5b77f8e0bc6213728c5140546040f0ee37f54",
        "RFC 4231 case 6 (131-byte key)");
}

static const char *kKey = "correct horse battery staple";
static const char *kNonce = "0123456789abcdef0123456789abcdef";

// What the server sends: HMAC over ts "\n" nonce "\n" body.
static String serverSig(const String &body, const char *ts, const char *nonce,
                        const char *key = kKey) {
  return WireAuth::signBody(body, key, String(ts) + "\n" + String(nonce));
}

TEST(a_properly_signed_reply_is_trusted) {
  const String body("door open\n");
  check(WireAuth::judgeReply(body, "1794000000", serverSig(body, "1794000000", kNonce), kNonce,
                             kKey) == WireAuth::RV_TRUSTED,
        "signed over ts, the nonce we sent, and the body: obeyed");
  String upper = serverSig(body, "1794000000", kNonce);
  upper.toLowerCase();
  std::string u = upper.c_str();
  for (char &c : u) c = static_cast<char>(toupper(c));
  check(WireAuth::judgeReply(body, "1794000000", String((" " + u + "\r\n").c_str()), kNonce,
                             kKey) == WireAuth::RV_TRUSTED,
        "case and surrounding whitespace in the header do not matter");
}

TEST(a_replayed_reply_is_refused) {
  // Recorded against one upload, played back against the next: the nonce has
  // changed, so the signature no longer covers what the door expects.
  const String body("door open\n");
  const String old = serverSig(body, "1794000000", "ffffffffffffffffffffffffffffffff");
  check(WireAuth::judgeReply(body, "1794000000", old, kNonce, kKey) ==
            WireAuth::RV_BAD_SIGNATURE,
        "a reply signed for a previous nonce is BAD_SIGNATURE");
  check(WireAuth::judgeReply(body, "1794000000", serverSig(body, "1794000000", kNonce), "",
                             kKey) == WireAuth::RV_NO_REQUEST,
        "with no upload outstanding, even a valid reply is unsolicited");
}

TEST(a_tampered_reply_is_refused) {
  const String body("door close\n");
  const String sig = serverSig(body, "1794000000", kNonce);
  check(WireAuth::judgeReply(String("door open\n"), "1794000000", sig, kNonce, kKey) ==
            WireAuth::RV_BAD_SIGNATURE,
        "the body changed in flight: refused");
  check(WireAuth::judgeReply(body, "1794000001", sig, kNonce, kKey) ==
            WireAuth::RV_BAD_SIGNATURE,
        "the timestamp changed in flight: refused");
  check(WireAuth::judgeReply(body, "1794000000", sig, kNonce, "another key") ==
            WireAuth::RV_BAD_SIGNATURE,
        "a server with a different key: refused");
  check(WireAuth::judgeReply(body, "1794000000", String("abc"), kNonce, kKey) ==
            WireAuth::RV_MALFORMED,
        "a truncated signature is MALFORMED");
}

TEST(the_unsigned_ack_is_quiet_and_unsigned_orders_are_loud) {
  check(WireAuth::judgeReply(String("{\"received\": 4, \"new\": 4}\n"), "", String(""), kNonce,
                             kKey) == WireAuth::RV_PLAIN_ACK,
        "the server's ordinary JSON ack is not reported as a broken channel");
  check(WireAuth::judgeReply(String(""), "", String(""), kNonce, kKey) == WireAuth::RV_PLAIN_ACK,
        "an empty body is the ordinary ack too");
  check(WireAuth::judgeReply(String("door open\n"), "", String(""), kNonce, kKey) ==
            WireAuth::RV_UNSIGNED_ORDERS,
        "orders with no signature are refused, and flagged as such");
  check(WireAuth::judgeReply(String("door open\n"), "1", String("x"), kNonce, "") ==
            WireAuth::RV_NO_KEY,
        "a door with no shared key obeys nothing");
}

static bool collect(const char *line, void *ctx) {
  static_cast<std::vector<std::string> *>(ctx)->push_back(line);
  return true;
}
static bool refuseAfterTwo(const char *line, void *ctx) {
  auto *v = static_cast<std::vector<std::string> *>(ctx);
  if (v->size() >= 2) return false;
  v->push_back(line);
  return true;
}

TEST(a_trusted_reply_splits_into_clean_command_lines) {
  std::vector<std::string> got;
  int q = 0, d = 0;
  WireAuth::splitCommands(String("  door open \r\n\n# a comment\nlock\nmaint 15"), 96, collect,
                          &got, q, d);
  check(got.size() == 3 && got[0] == "door open" && got[1] == "lock" && got[2] == "maint 15",
        "trimmed, blank lines and comments skipped, last line without a newline kept");
  check(q == 3 && d == 0, "three queued, none dropped");

  got.clear();
  const std::string longLine(96, 'x');
  WireAuth::splitCommands(String(("macs " + longLine + "\nbeep").c_str()), 96, collect, &got, q, d);
  check(got.size() == 1 && got[0] == "beep" && d == 1,
        "a line too long for the queue is DROPPED, not truncated into a different command");

  got.clear();
  WireAuth::splitCommands(String("a\nb\nc\nd"), 96, refuseAfterTwo, &got, q, d);
  check(q == 2 && d == 2, "a full queue counts as dropped, so the console can say so");
}

int main(int argc, char **argv) {
  return simtest_main(argc, argv, "wire_auth.cpp — what the door will obey");
}
