// Command-line parsing for the text command port (docs/spec.md §3).
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace ezpp {

constexpr size_t kMaxLine = 255;
constexpr size_t kMaxArgs = 8;

// Collects bytes into lines. feed() returns true when a full line is ready;
// read it with line(), then call reset(). '\r' is ignored. Over-long lines
// are flagged with overflowed() and should be answered with ERR 100.
class LineAssembler {
 public:
  bool feed(char c);
  const char* line() const { return buf_; }
  bool overflowed() const { return overflow_; }
  void reset() { len_ = 0; overflow_ = false; buf_[0] = 0; }

 private:
  char buf_[kMaxLine + 1] = {0};
  size_t len_ = 0;
  bool overflow_ = false;
};

// Splits a line in place into a keyword (upper-cased) and arguments.
struct Command {
  const char* keyword = "";
  const char* args[kMaxArgs] = {};
  size_t argc = 0;
};
Command parse_command(char* line);

// Case-insensitive compare of a keyword with an upper-case literal.
bool keyword_is(const char* keyword, const char* upper_literal);
// Parses an unsigned decimal; returns false on junk or overflow.
bool parse_u32(const char* s, uint32_t* out);
// Parses a decimal number such as -1.5, 2.5e-3; false on junk, inf or NaN.
bool parse_float(const char* s, float* out);
// Accepts ON/OFF/1/0. Returns false otherwise.
bool parse_on_off(const char* s, bool* out);

}  // namespace ezpp
