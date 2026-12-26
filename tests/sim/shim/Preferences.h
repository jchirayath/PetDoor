// Preferences.h — NVS, in memory.
//
// eventlog.cpp and schedule.cpp persist through Preferences. Here the store is
// a process-wide map, and every test runs in its own forked process (see
// check.h), so each starts with blank NVS — the state of a freshly flashed
// door — and nothing one test writes can leak into the next.
//
// Survives a simulated reboot within one test, which is the point: the event
// ring and the schedule are SUPPOSED to outlive a power cycle, and a test can
// call EventLog::begin() again and check that they did.

#pragma once

#include <stddef.h>
#include <stdint.h>

#include <cstring>
#include <map>
#include <string>
#include <vector>

namespace sim_nvs {
inline std::map<std::string, std::vector<uint8_t>> &store() {
  static std::map<std::string, std::vector<uint8_t>> s;
  return s;
}
}  // namespace sim_nvs

class Preferences {
 public:
  bool begin(const char *ns, bool readOnly = false) {
    ns_ = ns;
    readOnly_ = readOnly;
    return true;
  }
  void end() {}

  size_t putBytes(const char *key, const void *v, size_t n) {
    if (readOnly_) return 0;
    const uint8_t *p = static_cast<const uint8_t *>(v);
    sim_nvs::store()[k(key)] = std::vector<uint8_t>(p, p + n);
    return n;
  }
  size_t getBytes(const char *key, void *out, size_t n) {
    auto it = sim_nvs::store().find(k(key));
    if (it == sim_nvs::store().end()) return 0;
    const size_t m = it->second.size() < n ? it->second.size() : n;
    std::memcpy(out, it->second.data(), m);
    return m;
  }
  size_t getBytesLength(const char *key) {
    auto it = sim_nvs::store().find(k(key));
    return it == sim_nvs::store().end() ? 0 : it->second.size();
  }
  bool isKey(const char *key) { return sim_nvs::store().count(k(key)) != 0; }
  bool remove(const char *key) { return sim_nvs::store().erase(k(key)) != 0; }

#define SIM_PREF_SCALAR(Name, T)                                               \
  size_t put##Name(const char *key, T v) { return putBytes(key, &v, sizeof v); } \
  T get##Name(const char *key, T dflt = T()) {                                 \
    T v;                                                                       \
    return getBytes(key, &v, sizeof v) == sizeof v ? v : dflt;                 \
  }
  SIM_PREF_SCALAR(UChar, uint8_t)
  SIM_PREF_SCALAR(Char, int8_t)
  SIM_PREF_SCALAR(UShort, uint16_t)
  SIM_PREF_SCALAR(Short, int16_t)
  SIM_PREF_SCALAR(UInt, uint32_t)
  SIM_PREF_SCALAR(Int, int32_t)
  SIM_PREF_SCALAR(Bool, bool)
#undef SIM_PREF_SCALAR

 private:
  std::string k(const char *key) const { return ns_ + "/" + key; }
  std::string ns_;
  bool readOnly_ = false;
};
