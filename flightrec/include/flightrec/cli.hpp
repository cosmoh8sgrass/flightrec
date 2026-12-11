#pragma once

// Strict numbers on the command line. atoi() read "3s" as 3, "high" as priority 0
// and "port" as port 0, and the program ran with a value nobody asked for.

#include <cerrno>
#include <cstdlib>
#include <iostream>
#include <string>

namespace flightrec {

// A whole decimal number in [lo, hi], or false.
inline bool parse_int_in(const char* s, long lo, long hi, int& out) {
  if (s == nullptr) return false;
  const char* digits = (*s == '-') ? s + 1 : s;
  if (*digits < '0' || *digits > '9') return false;
  char* end = nullptr;
  errno = 0;
  const long v = std::strtol(s, &end, 10);
  if (errno != 0 || *end != '\0' || v < lo || v > hi) return false;
  out = static_cast<int>(v);
  return true;
}

// parse_int_in, or a "<tag> <opt> must be lo-hi" line on stderr and false.
inline bool parse_option(const char* tag, const std::string& opt, const char* value,
                         long lo, long hi, int& out) {
  if (parse_int_in(value, lo, hi, out)) return true;
  std::cerr << "[" << tag << "] " << opt << " must be a whole number " << lo << "-" << hi
            << ", not '" << (value ? value : "") << "'\n";
  return false;
}

}  // namespace flightrec
