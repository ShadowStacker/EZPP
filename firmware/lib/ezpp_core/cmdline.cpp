#include "cmdline.h"

#include <math.h>
#include <stdlib.h>

#include <ctype.h>

namespace ezpp {

bool LineAssembler::feed(char c) {
  if (c == '\r') return false;
  if (c == '\n') {
    buf_[len_] = 0;
    return true;
  }
  if (len_ < kMaxLine) {
    buf_[len_++] = c;
  } else {
    overflow_ = true;
  }
  return false;
}

Command parse_command(char* line) {
  Command cmd;
  char* p = line;
  size_t n = 0;
  const char* tokens[kMaxArgs + 1];
  while (*p && n < kMaxArgs + 1) {
    while (*p == ' ' || *p == '\t') *p++ = 0;
    if (!*p) break;
    tokens[n++] = p;
    while (*p && *p != ' ' && *p != '\t') ++p;
  }
  if (n == 0) return cmd;
  for (char* k = const_cast<char*>(tokens[0]); *k; ++k) *k = static_cast<char>(toupper(*k));
  cmd.keyword = tokens[0];
  for (size_t i = 1; i < n; ++i) cmd.args[cmd.argc++] = tokens[i];
  return cmd;
}

bool keyword_is(const char* keyword, const char* upper_literal) {
  while (*keyword && *upper_literal) {
    if (toupper(static_cast<unsigned char>(*keyword)) != *upper_literal) return false;
    ++keyword;
    ++upper_literal;
  }
  return *keyword == 0 && *upper_literal == 0;
}

bool parse_u32(const char* s, uint32_t* out) {
  if (!s || !*s) return false;
  uint64_t v = 0;
  for (; *s; ++s) {
    if (*s < '0' || *s > '9') return false;
    v = v * 10 + static_cast<uint64_t>(*s - '0');
    if (v > 0xFFFFFFFFull) return false;
  }
  *out = static_cast<uint32_t>(v);
  return true;
}

bool parse_float(const char* s, float* out) {
  if (!s || !*s) return false;
  char* end = nullptr;
  const double v = strtod(s, &end);
  if (!end || *end || !isfinite(v) || v > 3.4e38 || v < -3.4e38) return false;
  *out = static_cast<float>(v);
  return true;
}

bool parse_on_off(const char* s, bool* out) {
  if (keyword_is(s, "ON") || keyword_is(s, "1")) { *out = true; return true; }
  if (keyword_is(s, "OFF") || keyword_is(s, "0")) { *out = false; return true; }
  return false;
}

}  // namespace ezpp
