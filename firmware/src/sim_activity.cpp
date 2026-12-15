#include "sim_activity.h"

#include "acs_sampler.h"
#include "dut_power.h"
#include "dut_uart.h"
#include "markers.h"
#include "simwave.h"
#include "timebase.h"

namespace simact {
namespace {
bool g_active = false;
int64_t g_origin = 0;
uint64_t g_cycle = 0;
size_t g_idx = 0;

int64_t next_ns() {
  return g_origin + static_cast<int64_t>(g_cycle) * ezpp::kSimCycleMs * 1000000LL +
         static_cast<int64_t>(ezpp::sim_activity(g_idx).ms) * 1000000LL;
}
}  // namespace

void start(int64_t origin_ns) {
  g_origin = origin_ns;
  g_cycle = 0;
  g_idx = 0;
  g_active = true;
}

void stop() { g_active = false; }

void service() {
  if (!g_active) return;
  const int64_t now = timebase::now_ns();
  for (int guard = 0; guard < 32; ++guard) {
    const int64_t t = next_ns();
    if (t > now) break;
    const ezpp::SimActivity& a = ezpp::sim_activity(g_idx);
    // A switched-off node does nothing; with SIM:WAVE OFF there is no node.
    const bool powered = dut::on() && acs::sim_wave();
    if (a.kind == ezpp::kSimActMarker) {
      markers::sim_edge(a.arg, powered ? a.level : 0, t);
    } else if (powered) {
      char line[160];
      const size_t n = ezpp::sim_log_line(a.arg, g_cycle, static_cast<uint64_t>(t / 1000000), line,
                                          sizeof line);
      dut_uart::sim_line(line, n, t);
    }
    if (++g_idx == ezpp::sim_activity_count()) {
      g_idx = 0;
      ++g_cycle;
    }
  }
}

}  // namespace simact
