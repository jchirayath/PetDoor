// check.h — the smallest test runner that isolates a firmware module.
//
// Same check() as tests/host, plus one thing those tests do not need: every
// TEST runs in its own FORKED process.
//
// The firmware keeps its state in file-scope statics — the actuator's phase,
// its retry budget, the calibration verdict, the event ring — with no reset,
// because on the chip a reset is a reboot. Forking from a parent that has
// never touched them gives each test a freshly booted door, so no test can pass
// because of what the previous one left behind, and a crash in one is reported
// as that test failing rather than taking the rest of the file with it.
//
//   TEST(a_stalled_close_fails_open) { ... check(cond, "what it means"); }
//
//   ./test_actuator               run every test in the file
//   ./test_actuator stall wake    run the tests whose names contain either word
//   ./test_actuator -l            list them

#pragma once

#include <sys/wait.h>
#include <unistd.h>

#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

namespace simtest {

struct Case {
  const char *name;
  void (*fn)();
};

inline std::vector<Case> &cases() {
  static std::vector<Case> c;
  return c;
}

struct Registrar {
  Registrar(const char *name, void (*fn)()) { cases().push_back({name, fn}); }
};

inline int &checks() { static int n = 0; return n; }
inline const char *&current() { static const char *n = ""; return n; }
inline int &fails() { static int n = 0; return n; }

// Called on a failed check. The harness sets this to dump the door's recent
// history, so a failure says what the door was doing and not just that it was
// wrong.
inline void (*&onFail())() { static void (*f)() = nullptr; return f; }

}  // namespace simtest

inline void check(bool cond, const char *what) {
  ++simtest::checks();
  if (!cond) {
    ++simtest::fails();
    // Prefixed with the test's name so every failure has a stable identity:
    // that is what tests/KNOWN_ISSUES.md matches on.
    std::printf("  FAIL  [%s] %s\n", simtest::current(), what);
    if (simtest::onFail()) {
      void (*f)() = simtest::onFail();
      simtest::onFail() = nullptr;  // once per test is enough to read
      f();
    }
  }
}

// A check with numbers in it, because "travel took too long" without the two
// figures is a failure nobody can act on.
#define CHECKF(cond, ...)                                     \
  do {                                                        \
    char simtest_buf_[256];                                   \
    std::snprintf(simtest_buf_, sizeof simtest_buf_, __VA_ARGS__); \
    check((cond), simtest_buf_);                              \
  } while (0)

#define TEST(name)                                                       \
  static void name();                                                    \
  static simtest::Registrar simtest_reg_##name(#name, name);             \
  static void name()

inline int simtest_main(int argc, char **argv, const char *title) {
  using namespace simtest;
  std::vector<std::string> filters;
  for (int i = 1; i < argc; i++) {
    if (std::strcmp(argv[i], "-l") == 0) {
      for (auto &c : cases()) std::printf("%s\n", c.name);
      return 0;
    }
    filters.push_back(argv[i]);
  }
  std::printf("%s\n", title);
  int totalChecks = 0, totalFails = 0, ran = 0, crashed = 0;
  for (auto &c : cases()) {
    if (!filters.empty()) {
      bool hit = false;
      for (auto &f : filters) hit |= std::strstr(c.name, f.c_str()) != nullptr;
      if (!hit) continue;
    }
    ran++;
    std::fflush(stdout);
    int fds[2];
    if (pipe(fds) != 0) return 2;
    const pid_t pid = fork();
    if (pid == 0) {
      close(fds[0]);
      current() = c.name;
      c.fn();
      int out[2] = {checks(), fails()};
      ssize_t w = write(fds[1], out, sizeof out);
      (void)w;
      std::fflush(stdout);
      _exit(0);
    }
    close(fds[1]);
    int got[2] = {0, 0};
    const ssize_t r = read(fds[0], got, sizeof got);
    close(fds[0]);
    int status = 0;
    waitpid(pid, &status, 0);
    const bool clean = WIFEXITED(status) && WEXITSTATUS(status) == 0 && r == sizeof got;
    if (!clean) {
      crashed++;
      std::printf("  FAIL  [%s] CRASHED (status %d)\n", c.name, status);
      totalFails++;
      continue;
    }
    totalChecks += got[0];
    totalFails += got[1];
    std::printf("  %s  %s (%d checks)\n", got[1] ? "fail" : "ok  ", c.name, got[0]);
  }
  std::printf("%s %d tests, %d checks, %d failed%s\n", totalFails ? "FAILED" : "ok    ", ran,
              totalChecks, totalFails, crashed ? " (some crashed)" : "");
  return totalFails ? 1 : 0;
}
