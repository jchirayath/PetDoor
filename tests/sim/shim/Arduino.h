// Arduino.h — the simulator's board. NOT tests/host/Arduino.h.
//
// tests/host/Arduino.h is deliberately the smallest shim that compiles
// beacon.cpp, so a parser test cannot lean on behaviour the real core lacks.
// This one has a different job: run the door's real control modules — door,
// actuator, position, vibration, proximity, eventlog, maintenance, schedule —
// against a simulated door. So it carries a clock, GPIO and interrupts, and a
// String large enough for what those modules call.
//
// THE ONE SEMANTIC THAT MATTERS HERE: delay() advances simulated time, and the
// door plant moves while it does. DoorController::pulse() blocks in delay()
// for the press width, exactly as on the chip, so a 1,500 ms press costs 1,500
// simulated ms during which the door keeps travelling and the vibration sensor
// keeps counting. That is what makes the timing in these tests mean something.
//
// Like the host shim, it grows one method at a time: if a module starts calling
// something new, the build fails loudly rather than a stub quietly answering.

#pragma once

#include <stddef.h>
#include <stdint.h>

#include <cctype>
#include <cmath>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <string>

#define HIGH 1
#define LOW 0
#define INPUT 0x01
#define OUTPUT 0x03
#define INPUT_PULLUP 0x05
#define CHANGE 0x03
#define IRAM_ATTR
#define F(s) (s)

uint32_t millis();
void delay(uint32_t ms);
void pinMode(uint8_t pin, uint8_t mode);
void digitalWrite(uint8_t pin, uint8_t level);
int digitalRead(uint8_t pin);
inline int digitalPinToInterrupt(int pin) { return pin; }
inline bool digitalPinIsValid(int pin) { return pin >= 0 && pin <= 39; }
void attachInterrupt(int interrupt, void (*isr)(), int mode);
void detachInterrupt(int interrupt);

class String {
 public:
  String() = default;
  String(const char *s) : s_(s ? s : "") {}
  String(const char *s, unsigned int len) : s_(s, len) {}
  String(const uint8_t *s, unsigned int len) : s_(reinterpret_cast<const char *>(s), len) {}
  String(const std::string &s) : s_(s) {}
  explicit String(char c) : s_(1, c) {}
  explicit String(int v) : s_(std::to_string(v)) {}
  explicit String(unsigned int v) : s_(std::to_string(v)) {}
  explicit String(long v) : s_(std::to_string(v)) {}
  explicit String(unsigned long v) : s_(std::to_string(v)) {}
  String(float v, int decimals) {
    char b[32];
    std::snprintf(b, sizeof(b), "%.*f", decimals, static_cast<double>(v));
    s_ = b;
  }

  void reserve(size_t n) { s_.reserve(n); }
  const char *c_str() const { return s_.c_str(); }
  unsigned int length() const { return static_cast<unsigned int>(s_.size()); }

  String &operator+=(char c) { s_ += c; return *this; }
  String &operator+=(const char *s) { if (s) s_ += s; return *this; }
  String &operator+=(const String &o) { s_ += o.s_; return *this; }
  friend String operator+(const String &a, const String &b) { return String(a.s_ + b.s_); }
  friend String operator+(const String &a, const char *b) { return String(a.s_ + (b ? b : "")); }
  char operator[](size_t i) const { return s_[i]; }
  bool operator==(const char *o) const { return s_ == (o ? o : ""); }
  bool operator==(const String &o) const { return s_ == o.s_; }

  void toLowerCase() {
    for (char &c : s_) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
  }
  int indexOf(const char *needle) const {
    const size_t at = s_.find(needle);
    return at == std::string::npos ? -1 : static_cast<int>(at);
  }
  int indexOf(char c, unsigned int from = 0) const {
    const size_t at = s_.find(c, from);
    return at == std::string::npos ? -1 : static_cast<int>(at);
  }
  bool startsWith(const char *prefix) const { return s_.rfind(prefix, 0) == 0; }
  String substring(unsigned int from, unsigned int to) const {
    if (from > s_.size()) return String();
    if (to > s_.size()) to = static_cast<unsigned int>(s_.size());
    return to <= from ? String() : String(s_.substr(from, to - from));
  }
  void trim() {
    const size_t a = s_.find_first_not_of(" \t\r\n");
    if (a == std::string::npos) { s_.clear(); return; }
    const size_t b = s_.find_last_not_of(" \t\r\n");
    s_ = s_.substr(a, b - a + 1);
  }

  const std::string &std_str() const { return s_; }  // tests only

 private:
  std::string s_;
};

// Output only. Everything a module prints lands in text(), so a test can read
// what the console would have said.
class Stream {
 public:
  virtual ~Stream() = default;
  size_t printf(const char *fmt, ...) __attribute__((format(printf, 2, 3))) {
    char b[512];
    va_list ap;
    va_start(ap, fmt);
    const int n = std::vsnprintf(b, sizeof(b), fmt, ap);
    va_end(ap);
    out_ += b;
    return n < 0 ? 0 : static_cast<size_t>(n);
  }
  size_t print(const char *s) { out_ += s ? s : ""; return s ? std::strlen(s) : 0; }
  size_t print(const String &s) { return print(s.c_str()); }
  size_t print(int v) { return print(std::to_string(v).c_str()); }
  size_t print(unsigned v) { return print(std::to_string(v).c_str()); }
  size_t print(long v) { return print(std::to_string(v).c_str()); }
  size_t print(unsigned long v) { return print(std::to_string(v).c_str()); }
  size_t print(char c) { out_ += c; return 1; }
  size_t println() { out_ += "\r\n"; return 2; }
  template <typename T>
  size_t println(const T &v) { const size_t n = print(v); return n + println(); }
  const std::string &text() const { return out_; }
  void clear() { out_.clear(); }

 private:
  std::string out_;
};
