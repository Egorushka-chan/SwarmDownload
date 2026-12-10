// dcsctp_real — real-socket, real-thread, real-timer dcSCTP stand
// (PERFORMANCE_AUDIT.md §16: user-directed extension of the §15.13 simulator —
// instead of the discrete-event virtual clock, two REAL dcSCTP sockets of the
// exact Chromium-158 revision run over REAL loopback UDP sockets, serviced by
// two separate Windows threads with REAL system timers).
//
// Purpose: test whether the browser-measured slow draw (steady ~1-3 packet
// ping-pong, rate ≈ 5-8 MiB/s, immediate receiver SACKs, no delayed-ack fires)
// is reproduced by the same protocol code under real OS timing, seeded with an
// early-life packet gap (setup-time collapse hypothesis), and whether the
// pinned cwnd stays pinned when the sender pump dribbles one message per turn
// (renderer -> network-service IPC model) instead of bulk-enqueueing.
//
// Every packet send/recv, timer start/fire/stop and cwnd snapshot is logged to
// JSONL for the same analyzers used on the browser ETW traces.
//
// Measurement-only; no production code touched.

#include <algorithm>
#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <deque>
#include <map>
#include <mutex>
#include <optional>
#include <queue>
#include <random>
#include <string>
#include <thread>
#include <vector>

#include <winsock2.h>
#include <ws2tcpip.h>

#include "net/dcsctp/public/dcsctp_message.h"
#include "net/dcsctp/public/dcsctp_options.h"
#include "net/dcsctp/public/dcsctp_socket.h"
#include "net/dcsctp/public/dcsctp_socket_factory.h"
#include "net/dcsctp/public/timeout.h"
#include "rtc_base/logging.h"

namespace webrtc {
std::FILE*& LogSinkFile();
int& LoggingLevel();
}  // namespace webrtc

namespace {

using namespace dcsctp;

std::FILE* g_log = nullptr;
std::mutex g_log_mu;
uint64_t g_seq = 0;

int64_t NowUs() {
  return std::chrono::duration_cast<std::chrono::microseconds>(
             std::chrono::steady_clock::now().time_since_epoch())
      .count();
}

template <typename... Args>
void EmitF(const char* fmt, Args&&... args) {
  if (g_log == nullptr) return;
  std::lock_guard<std::mutex> lock(g_log_mu);
  std::fprintf(g_log, fmt, std::forward<Args>(args)...);
  std::fputc('\n', g_log);
}

std::map<uint32_t, const char*> kTimerNames = {
    {1, "t1-init"},         {2, "t1-cookie"},  {3, "t2-shutdown"},
    {4, "t3-rtx"},          {5, "delayed-ack"}, {6, "heartbeat-interval"},
    {7, "heartbeat-timeout"}, {8, "re-config"}};

const char* TimerName(TimeoutID id) {
  uint32_t timer_id = static_cast<uint32_t>(*id >> 32);
  auto it = kTimerNames.find(timer_id);
  return it != kTimerNames.end() ? it->second : "unknown";
}

struct Config {
  uint64_t mib = 16;
  uint64_t frame = 65536;
  uint64_t high_water = 1024 * 1024;
  uint64_t low_water = 512 * 1024;
  bool pump_async = true;        // one message per pump turn (IPC dribble)
  int pump_interval_us = 100;    // delay between async pump turns
  int dispatch_us = 0;           // per-node packet processing delay (real timer)
  int recv_stall_ms = 0;         // receiver message-delivery stall (a_rwnd drain model)
  uint64_t drop_every = 0;       // drop every Nth bulk packet (mid-session loss -> RTO)
  uint64_t drop_first = 0;       // drop first N post-connected sender packets
  int port_a = 56111;
  int port_b = 56112;
  const char* bind_ip = "127.0.0.1";  // pass the tunnel IP for browser-like RTT
  int seconds = 120;             // wall-clock cap
  int sample_ms = 2;             // cwnd sampling period
  uint64_t seed = 1;
  std::string tag = "real";
  bool verbose = false;
} g_cfg;

std::atomic<bool> g_done{false};
std::atomic<uint64_t> g_bytes_received{0};
uint64_t g_expected = 0;
int64_t g_t0 = 0;
std::atomic<uint64_t> g_bulk_sends{0};
std::atomic<uint64_t> g_dropped{0};

struct TimerEntry {
  int64_t when_us;
  uint64_t id;
  uint64_t gen;
  bool operator>(const TimerEntry& o) const { return when_us > o.when_us; }
};

struct DeliverEntry {
  int64_t when_us;
  std::vector<uint8_t> buf;
  int size;
  bool operator>(const DeliverEntry& o) const { return when_us > o.when_us; }
};

class NodeThread;

class RealTimeout : public Timeout {
 public:
  explicit RealTimeout(NodeThread* owner) : owner_(owner) {}
  ~RealTimeout() override { Stop(); }
  void Start(DurationMs duration, TimeoutID timeout_id) override;
  void Stop() override;

 private:
  friend class NodeThread;
  NodeThread* owner_;
  uint64_t active_id_ = 0;
  uint64_t gen_ = 0;
};

// All dcSCTP interaction for this node happens on this node's thread only.
class NodeThread : public DcSctpSocketCallbacks {
 public:
  NodeThread(std::string name, const DcSctpOptions& options, bool is_sender,
             int port, int peer_port)
      : name_(std::move(name)), is_sender_(is_sender), port_(port),
        peer_port_(peer_port) {
    sock_ = ::socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(static_cast<uint16_t>(port_));
    addr.sin_addr.s_addr = inet_addr(g_cfg.bind_ip);
    ::bind(sock_, reinterpret_cast<sockaddr*>(&addr), sizeof(addr));
    peer_addr_.sin_family = AF_INET;
    peer_addr_.sin_port = htons(static_cast<uint16_t>(peer_port_));
    peer_addr_.sin_addr.s_addr = addr.sin_addr.s_addr;
    // non-blocking for poll-driven loop
    u_long mode = 1;
    ::ioctlsocket(sock_, FIONBIO, &mode);
  }

  void Run() {
    factory_ = std::make_unique<DcSctpSocketFactory>();
    socket_ = factory_->Create(name_, *this, /*packet_observer=*/nullptr,
                               options_);
    socket_->SetBufferedAmountLowThreshold(StreamID(0), g_cfg.low_water);
    int64_t last_sample = 0;
    connected_since_us_ = 0;
    if (is_sender_) {
      socket_->Connect();
      pump_at_us_ = NowUs() + 2000;  // shortly after connect is negotiated
    }
    while (!g_done.load()) {
      int64_t now = NowUs();
      // 1. fire due timers
      while (!timers_.empty() && timers_.top().when_us <= now) {
        TimerEntry e = timers_.top();
        timers_.pop();
        auto it = live_ids_.find(e.id);
        if (it == live_ids_.end() || it->second != e.gen) continue;  // stopped
        EmitF(R"({"t":%lld,"ev":"t-fire","side":"%s","timer":"%s","id":%llu})",
              (long long)(now - g_t0), name_.c_str(), TimerName(
                  static_cast<TimeoutID>(e.id)), (unsigned long long)e.id);
        socket_->HandleTimeout(static_cast<TimeoutID>(e.id));
        now = NowUs();
      }
      // 2. deliver due packets (real-timer dispatch delay), then drain socket
      bool busy = false;
      while (!deliver_.empty() && deliver_.top().when_us <= now) {
        DeliverEntry e = deliver_.top();
        deliver_.pop();
        busy = true;
        EmitF(R"({"t":%lld,"ev":"recv","side":"%s","size":%d})",
              (long long)(NowUs() - g_t0), name_.c_str(), e.size);
        socket_->ReceivePacket(std::move(e.buf));
        if (g_done.load()) break;
      }
      for (;;) {
        char buf[70000];
        int n = ::recvfrom(sock_, buf, sizeof(buf), 0, nullptr, nullptr);
        if (n <= 0) break;
        busy = true;
        if (g_cfg.dispatch_us > 0) {
          deliver_.push({NowUs() + g_cfg.dispatch_us * 1000,
                         std::vector<uint8_t>(reinterpret_cast<uint8_t*>(buf),
                                              reinterpret_cast<uint8_t*>(buf) + n),
                         n});
        } else {
          EmitF(R"({"t":%lld,"ev":"recv","side":"%s","size":%d})",
                (long long)(NowUs() - g_t0), name_.c_str(), n);
          socket_->ReceivePacket(
              std::vector<uint8_t>(reinterpret_cast<uint8_t*>(buf),
                                   reinterpret_cast<uint8_t*>(buf) + n));
        }
        if (g_done.load()) break;
      }
      // 3. pump
      if (is_sender_ && now >= pump_at_us_ && !g_done.load()) {
        PumpOnce();
        busy = true;
      }
      // 4. sample metrics
      if (now - last_sample >= g_cfg.sample_ms * 1000) {
        last_sample = now;
        SampleMetrics(now);
      }
      // 5. wait for work: until next timer/delivery or next pump or socket data
      int64_t next = INT64_MAX;
      if (!timers_.empty()) next = timers_.top().when_us;
      if (!deliver_.empty()) next = std::min(next, deliver_.top().when_us);
      if (is_sender_) next = std::min(next, pump_at_us_);
      int64_t wait_us = next - NowUs();
      if (wait_us > 2000) wait_us = 2000;
      if (wait_us < 0) wait_us = 0;
      if (!busy) {
        fd_set r;
        FD_ZERO(&r);
        FD_SET(sock_, &r);
        timeval tv{(long)(wait_us / 1000000), (long)((wait_us % 1000000))};
        ::select(0, &r, nullptr, nullptr, &tv);
      }
    }
  }

  void PumpOnce() {
    if (g_bytes_received.load() >= g_expected) return;
    if (!g_cfg.pump_async) {
      // bench.html model: the JS loop enqueues frames synchronously until the
      // high-water mark, then waits on bufferedamountlow for the refill.
      while (socket_->buffered_amount(StreamID(0)) <= g_cfg.high_water &&
             bytes_sent_ < g_expected) {
        SendOneFrame();
      }
      return;
    }
    if (socket_->buffered_amount(StreamID(0)) > g_cfg.high_water) {
      pump_at_us_ = NowUs() + 1000;
      return;
    }
    SendOneFrame();
    if (bytes_sent_ < g_expected) {
      pump_at_us_ = NowUs() + g_cfg.pump_interval_us;
    }
  }

  void SendOneFrame() {
    std::vector<uint8_t> payload(g_cfg.frame, 'x');
    SendOptions options;
    options.unordered = IsUnordered(false);
    SendStatus status = socket_->Send(
        DcSctpMessage(StreamID(0), PPID(1), std::move(payload)), options);
    if (status != SendStatus::kSuccess) {
      EmitF(R"({"t":%lld,"ev":"send-failed","side":"%s","status":%d})",
            (long long)(NowUs() - g_t0), name_.c_str(), static_cast<int>(status));
      pump_at_us_ = NowUs() + 1000;
      return;
    }
    bytes_sent_ += g_cfg.frame;
  }

  // ---- DcSctpSocketCallbacks (all invoked on this node's thread) ----
  void SendPacket(std::span<const uint8_t> data) override {
    int64_t now = NowUs();
    if (is_sender_ && connected_) {
      uint64_t idx = ++g_bulk_sends;
      if (idx <= g_cfg.drop_first) {
        ++g_dropped;
        EmitF(R"({"t":%lld,"ev":"seed-drop","side":"%s","idx":%llu,"size":%zu})",
              (long long)(now - g_t0), name_.c_str(),
              (unsigned long long)idx, data.size());
        return;
      }
      if (g_cfg.drop_every > 0 && idx % g_cfg.drop_every == 0) {
        ++g_dropped;
        EmitF(R"({"t":%lld,"ev":"drop-every","side":"%s","idx":%llu,"size":%zu})",
              (long long)(now - g_t0), name_.c_str(),
              (unsigned long long)idx, data.size());
        return;
      }
    }
    EmitF(R"({"t":%lld,"ev":"send","side":"%s","size":%zu})",
          (long long)(now - g_t0), name_.c_str(), data.size());
    ::sendto(sock_, reinterpret_cast<const char*>(data.data()),
             static_cast<int>(data.size()), 0,
             reinterpret_cast<const sockaddr*>(&peer_addr_), sizeof(peer_addr_));
  }

  SendPacketStatus SendPacketWithStatus(std::span<const uint8_t> data) override {
    SendPacket(data);
    return SendPacketStatus::kSuccess;
  }

  std::unique_ptr<Timeout> CreateTimeout() override {
    return std::make_unique<RealTimeout>(this);
  }
  std::unique_ptr<Timeout> CreateTimeout(
      webrtc::TaskQueueBase::DelayPrecision precision) override {
    (void)precision;
    return std::make_unique<RealTimeout>(this);
  }
  uint32_t GetRandomInt(uint32_t low, uint32_t high) override {
    static thread_local std::mt19937 rng{static_cast<uint32_t>(g_cfg.seed)};
    return std::uniform_int_distribution<uint32_t>(low, high - 1)(rng);
  }
  webrtc::Timestamp Now() override {
    return webrtc::Timestamp::Millis((NowUs() - g_t0) / 1000);
  }

  void OnMessageReceived(DcSctpMessage message) override {
    // Receiver-delivery stall model (§16.8.3): the network service consumes the
    // reassembly queue by delivering messages to the renderer over IPC; if that
    // delivery lags, dcSCTP's rx buffer fills and the advertised a_rwnd drops
    // toward zero, freezing the sender. Sleeping HERE stalls exactly that
    // consumption path (the SACK/advertise logic runs on this thread too).
    if (g_cfg.recv_stall_ms > 0) {
      std::this_thread::sleep_for(std::chrono::milliseconds(g_cfg.recv_stall_ms));
    }
    uint64_t total = g_bytes_received += message.payload().size();
    EmitF(R"({"t":%lld,"ev":"msg-recv","side":"%s","size":%zu,"total":%llu})",
          (long long)(NowUs() - g_t0), name_.c_str(), message.payload().size(),
          (unsigned long long)total);
    if (total >= g_expected && !g_done.exchange(true)) {
      EmitF(R"({"t":%lld,"ev":"done"})", (long long)(NowUs() - g_t0));
    }
  }
  void OnError(ErrorKind error, absl::string_view message) override {
    EmitF(R"({"t":%lld,"ev":"on-error","side":"%s","kind":%d})",
          (long long)(NowUs() - g_t0), name_.c_str(), static_cast<int>(error));
  }
  void OnAborted(ErrorKind error, absl::string_view message) override {
    EmitF(R"({"t":%lld,"ev":"on-aborted","side":"%s","kind":%d})",
          (long long)(NowUs() - g_t0), name_.c_str(), static_cast<int>(error));
    g_done.store(true);
  }
  void OnConnected() override {
    connected_ = true;
    EmitF(R"({"t":%lld,"ev":"connected","side":"%s"})",
          (long long)(NowUs() - g_t0), name_.c_str());
    if (is_sender_) pump_at_us_ = NowUs();
  }
  void OnClosed() override {}
  void OnConnectionRestarted() override {}
  void OnStreamsResetFailed(std::span<const StreamID>, absl::string_view) override {}
  void OnStreamsResetPerformed(std::span<const StreamID>) override {}
  void OnIncomingStreamsReset(std::span<const StreamID>) override {}
  void OnBufferedAmountLow(StreamID) override {
    if (is_sender_) pump_at_us_ = NowUs();
  }
  void OnTotalBufferedAmountLow() override {}

  void set_options(DcSctpOptions o) { options_ = std::move(o); }

 private:
  void SampleMetrics(int64_t now) {
    std::optional<Metrics> m = socket_->GetMetrics();
    if (!m.has_value()) return;
    EmitF(R"({"t":%lld,"ev":"m","side":"%s","cwnd":%zu,"srtt":%d,"rtxp":%zu,"unacked":%zu,"rwnd":%u,"buffered":%zu})",
          (long long)(now - g_t0), name_.c_str(), m->cwnd_bytes, m->srtt_ms,
          m->rtx_packets_count, m->unack_data_count, m->peer_rwnd_bytes,
          socket_->buffered_amount(StreamID(0)));
  }

  friend class RealTimeout;
  std::string name_;
  bool is_sender_;
  int port_;
  int peer_port_;
  SOCKET sock_ = INVALID_SOCKET;
  sockaddr_in peer_addr_{};
  std::unique_ptr<DcSctpSocketFactory> factory_;
  std::unique_ptr<DcSctpSocketInterface> socket_;
  DcSctpOptions options_;
  std::priority_queue<TimerEntry, std::vector<TimerEntry>,
                      std::greater<TimerEntry>>
      timers_;
  std::priority_queue<DeliverEntry, std::vector<DeliverEntry>,
                      std::greater<DeliverEntry>>
      deliver_;
  std::map<uint64_t, uint64_t> live_ids_;  // id -> expected gen
  bool connected_ = false;
  int64_t pump_at_us_ = INT64_MAX;
  int64_t connected_since_us_ = 0;
  uint64_t bytes_sent_ = 0;
};

void RealTimeout::Start(DurationMs duration, TimeoutID timeout_id) {
  Stop();
  int64_t now = NowUs();
  active_id_ = *timeout_id;
  uint64_t gen = ++gen_;
  int64_t fire_at = now + static_cast<int64_t>(*duration) * 1000;
  EmitF(R"({"t":%lld,"ev":"t-start","side":"A","timer":"%s","id":%llu,"dur":%lld})",
        (long long)(now - g_t0), TimerName(timeout_id),
        (unsigned long long)*timeout_id, (long long)*duration);
  owner_->live_ids_[*timeout_id] = gen;
  owner_->timers_.push({fire_at, *timeout_id, gen});
}
void RealTimeout::Stop() {
  if (active_id_ != 0) {
    owner_->live_ids_.erase(active_id_);
    EmitF(R"({"t":%lld,"ev":"t-stop","timer":"%s","id":%llu})",
          (long long)(NowUs() - g_t0),
          TimerName(static_cast<TimeoutID>(active_id_)),
          (unsigned long long)active_id_);
    active_id_ = 0;
  }
}

DcSctpOptions MakeOptions() {
  DcSctpOptions options;  // library defaults incl. mtu = kMaxSafeMTUSize = 1191
  // media/sctp/dcsctp_transport.cc CreateDcSctpOptions overrides:
  options.max_timer_backoff_duration = DurationMs(3000);
  options.max_retransmissions = std::nullopt;
  options.max_init_retransmits = std::nullopt;
  options.per_stream_send_queue_limit = 16u * 1024 * 1024;
  options.max_send_buffer_size = std::numeric_limits<size_t>::max();
  options.enable_message_interleaving = false;
  options.max_message_size = 256 * 1024;
  return options;
}

}  // namespace

int main(int argc, char** argv) {
  WSADATA wsa;
  WSAStartup(MAKEWORD(2, 2), &wsa);
  auto need = [&](int i) -> const char* {
    if (i + 1 >= argc) {
      std::fprintf(stderr, "missing value for %s\n", argv[i]);
      std::exit(2);
    }
    return argv[i + 1];
  };
  std::string out = "real.jsonl";
  for (int i = 1; i < argc; ++i) {
    std::string a = argv[i];
    if (a == "--mib") g_cfg.mib = std::strtoull(need(i++), nullptr, 10);
    else if (a == "--frame") g_cfg.frame = std::strtoull(need(i++), nullptr, 10);
    else if (a == "--high-water") g_cfg.high_water = std::strtoull(need(i++), nullptr, 10);
    else if (a == "--low-water") g_cfg.low_water = std::strtoull(need(i++), nullptr, 10);
    else if (a == "--pump-sync") g_cfg.pump_async = false;
    else if (a == "--pump-interval-us") g_cfg.pump_interval_us = std::atoi(need(i++));
    else if (a == "--drop-first") g_cfg.drop_first = std::strtoull(need(i++), nullptr, 10);
    else if (a == "--dispatch-us") g_cfg.dispatch_us = std::atoi(need(i++));
    else if (a == "--recv-stall-ms") g_cfg.recv_stall_ms = std::atoi(need(i++));
    else if (a == "--drop-every") g_cfg.drop_every = std::strtoull(need(i++), nullptr, 10);
    else if (a == "--port-a") g_cfg.port_a = std::atoi(need(i++));
    else if (a == "--port-b") g_cfg.port_b = std::atoi(need(i++));
    else if (a == "--bind") g_cfg.bind_ip = need(i++);
    else if (a == "--seconds") g_cfg.seconds = std::atoi(need(i++));
    else if (a == "--sample-ms") g_cfg.sample_ms = std::atoi(need(i++));
    else if (a == "--seed") g_cfg.seed = std::strtoull(need(i++), nullptr, 10);
    else if (a == "--out") out = need(i++);
    else if (a == "--tag") g_cfg.tag = need(i++);
    else { std::fprintf(stderr, "unknown arg %s\n", argv[i]); return 2; }
  }
  g_expected = g_cfg.mib * 1024 * 1024;
  g_t0 = NowUs();
  g_log = std::fopen(out.c_str(), "w");
  if (g_log == nullptr) {
    std::fprintf(stderr, "cannot open %s\n", out.c_str());
    return 2;
  }
  {
    std::lock_guard<std::mutex> lock(g_log_mu);
    std::fprintf(g_log,
                 R"({"ev":"config","tag":"%s","mib":%llu,"frame":%llu,"high_water":%llu,"low_water":%llu,"pump_async":%d,"pump_interval_us":%d,"drop_first":%llu,"seed":%llu})",
                 g_cfg.tag.c_str(), (unsigned long long)g_cfg.mib,
                 (unsigned long long)g_cfg.frame,
                 (unsigned long long)g_cfg.high_water,
                 (unsigned long long)g_cfg.low_water, g_cfg.pump_async ? 1 : 0,
                 g_cfg.pump_interval_us, (unsigned long long)g_cfg.drop_first,
                 (unsigned long long)g_cfg.seed);
    std::fputc('\n', g_log);
  }

  NodeThread* a = new NodeThread("A", MakeOptions(), true, g_cfg.port_a, g_cfg.port_b);
  NodeThread* b = new NodeThread("B", MakeOptions(), false, g_cfg.port_b, g_cfg.port_a);
  std::thread ta([&] { a->Run(); });
  std::thread tb([&] { b->Run(); });
  int64_t deadline = NowUs() + static_cast<int64_t>(g_cfg.seconds) * 1000000;
  while (!g_done.load() && NowUs() < deadline) std::this_thread::sleep_for(std::chrono::milliseconds(5));
  g_done.store(true);
  ta.join();
  tb.join();
  // Intentionally leak a/b (same as the virtual-clock sim): dcSCTP sockets must
  // outlive any scheduled closures; destroying them at exit corrupts the heap.
  int64_t t_end = NowUs();
  double secs = static_cast<double>(t_end - g_t0) / 1e6;
  double mibps = static_cast<double>(g_bytes_received.load()) / 1048576.0 / (secs > 0 ? secs : 1);
  {
    std::lock_guard<std::mutex> lock(g_log_mu);
    std::fprintf(g_log,
                 R"({"ev":"summary","done":%d,"ms":%lld,"received":%llu,"expected":%llu,"miw_per_s_wall":%.3f,"dropped":%llu})",
                 g_bytes_received.load() >= g_expected ? 1 : 0,
                 (long long)((t_end - g_t0) / 1000),
                 (unsigned long long)g_bytes_received.load(),
                 (unsigned long long)g_expected, mibps,
                 (unsigned long long)g_dropped.load());
    std::fputc('\n', g_log);
  }
  std::fclose(g_log);
  return g_bytes_received.load() >= g_expected ? 0 : 1;
}
