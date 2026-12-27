#include "wire_auth.h"

// Only the uploader uses this, so a WiFi-less build compiles none of it and
// the image size of `-DPETDOOR_ENABLE_WIFI=0` is unchanged.
#if PETDOOR_ENABLE_WIFI

#include <mbedtls/md.h>
#include <string.h>

namespace WireAuth {

String signBody(const String &body, const char *key, const String &timestamp) {
  const mbedtls_md_info_t *info = mbedtls_md_info_from_type(MBEDTLS_MD_SHA256);
  if (info == nullptr) return String();

  mbedtls_md_context_t ctx;
  mbedtls_md_init(&ctx);
  if (mbedtls_md_setup(&ctx, info, 1) != 0) {
    mbedtls_md_free(&ctx);
    return String();
  }
  mbedtls_md_hmac_starts(&ctx, reinterpret_cast<const unsigned char *>(key), strlen(key));
  // Sign timestamp + body, not body alone: without the timestamp inside the
  // signature an eavesdropper could replay an old batch verbatim.
  mbedtls_md_hmac_update(&ctx, reinterpret_cast<const unsigned char *>(timestamp.c_str()),
                         timestamp.length());
  mbedtls_md_hmac_update(&ctx, reinterpret_cast<const unsigned char *>("\n"), 1);
  mbedtls_md_hmac_update(&ctx, reinterpret_cast<const unsigned char *>(body.c_str()),
                         body.length());
  unsigned char out[32];
  mbedtls_md_hmac_finish(&ctx, out);
  mbedtls_md_free(&ctx);

  static const char hexd[] = "0123456789abcdef";
  String hex;
  hex.reserve(64);
  for (int i = 0; i < 32; i++) {
    hex += hexd[out[i] >> 4];
    hex += hexd[out[i] & 0x0F];
  }
  return hex;
}

ReplyVerdict judgeReply(const String &body, const String &timestamp,
                        const String &signature, const char *nonce, const char *key) {
  // No outstanding nonce means no upload is waiting on a reply, so anything
  // arriving now is unsolicited by definition.
  if (nonce == nullptr || nonce[0] == '\0') return RV_NO_REQUEST;
  // No key means no way to tell the server from anyone else. Log uploads can
  // survive that; taking orders cannot.
  if (key == nullptr || key[0] == '\0') return RV_NO_KEY;
  if (!signature.length()) {
    // The server signs a reply ONLY when it carries commands. An upload that
    // finds an empty queue gets a plain JSON acknowledgement with no signature
    // at all, which is correct and expected — and must not be reported as a
    // broken channel. Two diagnoses in one session concluded remote control
    // was dead because of exactly that noise. An unsigned body is still never
    // obeyed; only which complaint it earns differs.
    const char *p = body.c_str();
    while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') p++;
    if (*p == '\0' || *p == '{') return RV_PLAIN_ACK;
    return RV_UNSIGNED_ORDERS;
  }
  // Signed material is  ts + "\n" + nonce + "\n" + body.  signBody() puts a
  // newline after its `timestamp` argument, so passing ts+"\n"+nonce yields
  // exactly that, and matches what the server computes.
  const String expect = signBody(body, key, timestamp + "\n" + String(nonce));
  if (!expect.length()) return RV_NO_HASH;
  String got = signature;
  got.trim();
  got.toLowerCase();
  if (got.length() != expect.length()) return RV_MALFORMED;
  // Length-constant compare, so a wrong signature cannot be narrowed down by
  // timing how long the rejection took.
  uint8_t diff = 0;
  for (size_t i = 0; i < expect.length(); i++) diff |= expect[i] ^ got[i];
  return diff ? RV_BAD_SIGNATURE : RV_TRUSTED;
}

void splitCommands(const String &body, size_t maxLen,
                   bool (*sink)(const char *line, void *ctx), void *ctx,
                   int &queued, int &dropped) {
  queued = dropped = 0;
  int start = 0;
  while (start < static_cast<int>(body.length())) {
    int nl = body.indexOf('\n', start);
    if (nl < 0) nl = body.length();
    String line = body.substring(start, nl);
    line.trim();
    start = nl + 1;
    if (!line.length() || line.startsWith("#")) continue;
    if (line.length() >= maxLen) {
      dropped++;
      continue;
    }
    if (sink(line.c_str(), ctx)) queued++;
    else dropped++;
  }
}

}  // namespace WireAuth

#endif  // PETDOOR_ENABLE_WIFI
