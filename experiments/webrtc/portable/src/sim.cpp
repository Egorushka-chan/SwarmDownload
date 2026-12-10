// dcsctp_sim — minimal reproducible harness for the SwarmDownload DataChannel
// investigation (PERFORMANCE_AUDIT.md §15.11-15.12 hypothesis test).
//
// Runs two REAL dcSCTP sockets (exact revision fb1c41a93d92d4188f068f437d80ef2c4b50c3a9
// = third_party/webrtc pin of Chromium 158.0.8127.107) over a discrete-event
// virtual clock, records every packet, timer start/stop/fire and congestion
// metrics into a JSONL event log.
//
// Socket options default to the Chromium integration profile
// (media/sctp/dcsctp_transport.cc CreateDcSctpOptions), not the library
// defaults. --dcsctp-default-options restores the library defaults.
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <functional>
#include <limits>
#include <map>
#include <optional>
#include <queue>
#include <random>
#include <string>
#include <string_view>
#include <vector>

#include "net/dcsctp/public/dcsctp_message.h"
#include "net/dcsctp/public/dcsctp_options.h"
#include "net/dcsctp/public/dcsctp_socket.h"
#include "net/dcsctp/public/dcsctp_socket_factory.h"
#include "net/dcsctp/public/timeout.h"
#include "rtc_base/logging.h"

namespace webrtc {
// Defined by the shim rtc_base/logging.h.
std::FILE*& LogSinkFile();
int& LoggingLevel();
}  // namespace webrtc

namespace {

using namespace dcsctp;

std::string g_out_path = "events.jsonl";
std::FILE* g_events = nullptr;
uint64_t g_now = 0;
uint64_t g_seq = 0;
std::mt19937 g_rng;

std::map<uint32_t, const char*> kTimerNames = {
    {1, "t1-init"},      {2, "t1-cookie"},        {3, "t2-shutdown"},
    {4, "t3-rtx"},       {5, "delayed-ack"},      {6, "heartbeat-interval"},
    {7, "heartbeat-timeout"}, {8, "re-config"}};

const char* TimerName(TimeoutID id) {
  uint32_t timer_id = static_cast<uint32_t>(*id >> 32);
  auto it = kTimerNames.find(timer_id);
  return it != kTimerNames.end() ? it->second : "unknown";
}

template <typename... Args>
void EmitF(const char* fmt, Args&&... args) {
  if (g_events != nullptr) {
    std::fprintf(g_events, fmt, std::forward<Args>(args)...);
    std::fprintf(g_events, "\n");
  }
}

// ---- discrete event clock ----
using EventFn = std::function<void()>;
struct Event {
  uint64_t time;
  uint64_t seq;
  EventFn fn;
  bool operator>(const Event& other) const {
    return time != other.time ? time > other.time : seq > other.seq;
  }
};
std::priority_queue<Event, std::vector<Event>, std::greater<Event>> g_queue;
uint64_t g_events_run = 0;
uint64_t g_max_events = 30'000'000;
uint64_t g_max_time_ms = 300'000;

void ScheduleAt(uint64_t time, EventFn fn) {
  g_queue.push({time, g_seq++, std::move(fn)});
}

// Host stalls: frozen intervals; an event scheduled inside one effectively
// runs at the interval's end. One-sided stalls model starvation of a single
// browser process's network thread: 'a' stalls node A only, 'b' node B only,
// 'both' freezes the whole event loop.
struct HostStall {
  uint64_t start;
  uint64_t end;
  int side;  // 0 = both, 1 = A, 2 = B
};
std::vector<HostStall> g_stalls;

uint64_t EffectiveTimeFor(int side, uint64_t t) {
  for (const auto& s : g_stalls) {
    if (s.side != 0 && s.side != side) {
      continue;
    }
    if (t >= s.start && t < s.end) {
      t = s.end;
    }
  }
  return t;
}

uint64_t g_bytes_sent = 0;
uint64_t g_bytes_received = 0;
uint64_t g_expected = 0;
bool g_done = false;
uint64_t g_done_at = 0;
uint64_t g_transfer_start = 0;

// ---- configuration ----
struct Config {
  uint64_t mib = 16;
  uint64_t frame = 16384;
  bool chromium_options = true;
  int delayed_ack_ms = -1;  // -1 = keep profile default
  int rto_min_ms = -1;
  uint64_t cwnd_mtus = 10;
  uint64_t immediate_sack_under = 10;
  int max_burst = 4;
  bool interleaving = false;
  uint64_t delay_ms = 0;
  uint64_t jitter_ms = 0;
  double loss_percent = 0.0;
  uint64_t rx_buffer_packets = 0;  // 0 = unlimited kernel buffer at receivers
  uint64_t high_water = 1024 * 1024;
  uint64_t low_water = 512 * 1024;
  uint64_t pump_latency_ms = 0;
  bool pump_async = false;  // one message per event turn (IPC dribble model)
  uint64_t drop_first = 0;  // drop the first N post-connected sender packets once
  uint64_t seed = 1;
  bool verbose = false;
  std::string tag = "run";
} g_cfg;
uint64_t g_bulk_packets_emitted = 0;

class SimNode;

SimNode* g_sender = nullptr;

class SimTimeout : public dcsctp::Timeout {
 public:
  SimTimeout(std::string side, dcsctp::DcSctpSocketInterface* socket)
      : side_(std::move(side)), side_id_(side_ == "A" ? 1 : 2),
        socket_(socket) {}
  ~SimTimeout() override { Stop(); }
  void Start(dcsctp::DurationMs duration, dcsctp::TimeoutID timeout_id) override {
    Stop();
    uint64_t ms = static_cast<uint64_t>(*duration);
    active_id_ = *timeout_id;
    uint64_t fire_at = EffectiveTimeFor(side_id_, g_now + ms);
    EmitF(R"({"t":%llu,"seq":%llu,"ev":"t-start","side":"%s","timer":"%s","id":%llu,"dur":%llu,"sched":%llu})",
          (unsigned long long)g_now, (unsigned long long)g_seq++,
          side_.c_str(), TimerName(timeout_id), (unsigned long long)*timeout_id,
          (unsigned long long)ms, (unsigned long long)fire_at);
    uint64_t generation = generation_;
    ScheduleAt(fire_at, [this, generation, timeout_id]() {
      if (generation != generation_) {
        return;  // stopped or restarted after scheduling
      }
      active_id_ = 0;
      ++generation_;  // one-shot: guard against double fire
      EmitF(R"({"t":%llu,"seq":%llu,"ev":"t-fire","side":"%s","timer":"%s","id":%llu})",
            (unsigned long long)g_now, (unsigned long long)g_seq++,
            side_.c_str(), TimerName(timeout_id),
            (unsigned long long)*timeout_id);
      socket_->HandleTimeout(timeout_id);
    });
  }
  void Stop() override {
    if (active_id_ != 0) {
      EmitF(R"({"t":%llu,"seq":%llu,"ev":"t-stop","side":"%s","timer":"%s","id":%llu})",
            (unsigned long long)g_now, (unsigned long long)g_seq++,
            side_.c_str(),
            TimerName(static_cast<dcsctp::TimeoutID>(active_id_)),
            (unsigned long long)active_id_);
      active_id_ = 0;
      ++generation_;
    }
  }

 private:
  std::string side_;
  int side_id_;
  dcsctp::DcSctpSocketInterface* socket_;
  uint64_t active_id_ = 0;
  uint64_t generation_ = 0;
};

class SimNode : public dcsctp::DcSctpSocketCallbacks {
 public:
  SimNode(std::string name, const DcSctpOptions& options, bool is_sender)
      : name_(std::move(name)), side_id_(name_ == "A" ? 1 : 2),
        is_sender_(is_sender) {
    factory_ = std::make_unique<dcsctp::DcSctpSocketFactory>();
    socket_ = factory_->Create(name_, *this,
                               /*packet_observer=*/nullptr, options);
    socket_->SetBufferedAmountLowThreshold(StreamID(0), g_cfg.low_water);
  }

  void Connect() { socket_->Connect(); }

  // Kernel UDP receive buffer model: packets arriving while the node's
  // "network thread" is asleep queue here; overflow drops the newly arrived
  // packet (models OS socket buffer pressure on a slow-dispatching process).
  void Deliver(std::vector<uint8_t> buf) {
    if (g_cfg.rx_buffer_packets > 0 &&
        kernel_queue_.size() >= g_cfg.rx_buffer_packets) {
      EmitF(R"({"t":%llu,"ev":"rx-drop","side":"%s","queued":%zu})",
            (unsigned long long)g_now, name_.c_str(), kernel_queue_.size());
      return;
    }
    kernel_queue_.push_back(std::move(buf));
    DrainKernelQueue();
  }

  void DrainKernelQueue() {
    while (!kernel_queue_.empty()) {
      std::vector<uint8_t> buf = std::move(kernel_queue_.front());
      kernel_queue_.pop_front();
      EmitF(R"({"t":%llu,"seq":%llu,"ev":"recv","side":"%s","size":%zu})",
            (unsigned long long)g_now, (unsigned long long)g_seq++,
            name_.c_str(), buf.size());
      socket_->ReceivePacket(buf);
    }
  }

  // ---- DcSctpSocketCallbacks ----
  void SendPacket(std::span<const uint8_t> data) override {
    EmitF(R"({"t":%llu,"seq":%llu,"ev":"send","side":"%s","size":%zu})",
          (unsigned long long)g_now, (unsigned long long)g_seq++,
          name_.c_str(), data.size());
    if (is_sender_ && connected_) {
      ++g_bulk_packets_emitted;
      if (g_bulk_packets_emitted <= g_cfg.drop_first) {
        EmitF(R"({"t":%llu,"ev":"seed-drop","side":"%s","idx":%llu,"size":%zu})",
              (unsigned long long)g_now, name_.c_str(),
              (unsigned long long)g_bulk_packets_emitted, data.size());
        return;  // dropped once, models an early-life packet gap
      }
    }
    if (g_cfg.loss_percent > 0.0 &&
        std::uniform_real_distribution<>(0.0, 100.0)(g_rng) <
            g_cfg.loss_percent) {
      return;  // dropped
    }
    uint64_t jitter = 0;
    if (g_cfg.jitter_ms > 0) {
      jitter =
          std::uniform_int_distribution<uint64_t>(0, g_cfg.jitter_ms)(g_rng);
    }
    SimNode* peer = peer_;
    ScheduleAt(
        EffectiveTimeFor(peer->side_id_, g_now + g_cfg.delay_ms + jitter),
        [peer, buf = std::vector<uint8_t>(data.begin(), data.end())]() {
          peer->Deliver(std::move(buf));
        });
  }

  dcsctp::SendPacketStatus SendPacketWithStatus(
      std::span<const uint8_t> data) override {
    SendPacket(data);
    return dcsctp::SendPacketStatus::kSuccess;
  }

  std::unique_ptr<dcsctp::Timeout> CreateTimeout(
      webrtc::TaskQueueBase::DelayPrecision precision) override {
    (void)precision;
    return std::make_unique<SimTimeout>(name_, socket_.get());
  }
  std::unique_ptr<dcsctp::Timeout> CreateTimeout() override {
    return std::make_unique<SimTimeout>(name_, socket_.get());
  }
  uint32_t GetRandomInt(uint32_t low, uint32_t high) override {
    return std::uniform_int_distribution<uint32_t>(low, high - 1)(g_rng);
  }
  webrtc::Timestamp Now() override { return webrtc::Timestamp::Millis(g_now); }

  void OnMessageReceived(DcSctpMessage message) override {
    g_bytes_received += message.payload().size();
    EmitF(R"({"t":%llu,"seq":%llu,"ev":"msg-recv","side":"%s","size":%zu,"total":%llu})",
          (unsigned long long)g_now, (unsigned long long)g_seq++,
          name_.c_str(), message.payload().size(),
          (unsigned long long)g_bytes_received);
    if (g_bytes_received >= g_expected && !g_done) {
      Finish();
    }
  }
  void OnError(dcsctp::ErrorKind error, absl::string_view message) override {
    EmitF(R"({"t":%llu,"ev":"on-error","side":"%s","kind":%d})",
          (unsigned long long)g_now, name_.c_str(), static_cast<int>(error));
    std::fprintf(stderr, "%s on-error: %.*s\n", name_.c_str(),
                 static_cast<int>(message.size()), message.data());
  }
  void OnAborted(dcsctp::ErrorKind error, absl::string_view message) override {
    EmitF(R"({"t":%llu,"ev":"on-aborted","side":"%s","kind":%d})",
          (unsigned long long)g_now, name_.c_str(), static_cast<int>(error));
    std::fprintf(stderr, "%s on-aborted: %.*s\n", name_.c_str(),
                 static_cast<int>(message.size()), message.data());
    if (!g_done) {
      g_done = true;
      g_done_at = g_now;
    }
  }
  void OnConnected() override {
    EmitF(R"({"t":%llu,"ev":"connected","side":"%s"})",
          (unsigned long long)g_now, name_.c_str());
    connected_ = true;
    if (is_sender_) {
      SchedulePump();
    }
  }
  void OnClosed() override {}
  void OnConnectionRestarted() override {}
  void OnStreamsResetFailed(std::span<const StreamID>,
                            absl::string_view) override {}
  void OnStreamsResetPerformed(std::span<const StreamID>) override {}
  void OnIncomingStreamsReset(std::span<const StreamID>) override {}
  void OnBufferedAmountLow(StreamID stream_id) override {
    EmitF(R"({"t":%llu,"seq":%llu,"ev":"buffered-low","side":"%s","buffered":%zu})",
          (unsigned long long)g_now, (unsigned long long)g_seq++,
          name_.c_str(), socket_->buffered_amount(stream_id));
    if (is_sender_) {
      SchedulePump();
    }
  }
  void OnTotalBufferedAmountLow() override {}

  // ---- transfer driver (mirrors bench.html sender loop) ----
  void Pump() {
    ScheduleAt(EffectiveTimeFor(side_id_, g_now + g_cfg.pump_latency_ms),
               [this]() { PumpNow(); });
  }

  void PumpNow() {
    if (g_cfg.pump_async) {
      // Model the browser's renderer->network-service dribble: one message per
      // task turn, next turn scheduled immediately (the network service thread
      // processes each enqueue as a separate event).
      std::vector<uint8_t> payload(g_cfg.frame, 'x');
      SendOptions options;
      options.unordered = dcsctp::IsUnordered(false);
      dcsctp::SendStatus status =
          socket_->Send(dcsctp::DcSctpMessage(StreamID(0), dcsctp::PPID(1),
                                              std::move(payload)),
                        options);
      if (status != dcsctp::SendStatus::kSuccess) {
        EmitF(R"({"t":%llu,"ev":"send-failed","side":"%s","status":%d})",
              (unsigned long long)g_now, name_.c_str(),
              static_cast<int>(status));
        return;
      }
      g_bytes_sent += g_cfg.frame;
      if (g_bytes_sent < g_expected &&
          socket_->buffered_amount(StreamID(0)) <= g_cfg.high_water) {
        SchedulePump();
      }
      return;
    }
    size_t sent_here = 0;
    while (socket_->buffered_amount(StreamID(0)) <= g_cfg.high_water) {
      std::vector<uint8_t> payload(g_cfg.frame, 'x');
      SendOptions options;
      options.unordered = dcsctp::IsUnordered(false);
      dcsctp::SendStatus status =
          socket_->Send(dcsctp::DcSctpMessage(StreamID(0), dcsctp::PPID(1),
                                              std::move(payload)),
                        options);
      if (status != dcsctp::SendStatus::kSuccess) {
        EmitF(R"({"t":%llu,"ev":"send-failed","side":"%s","status":%d})",
              (unsigned long long)g_now, name_.c_str(),
              static_cast<int>(status));
        break;
      }
      g_bytes_sent += g_cfg.frame;
      ++sent_here;
      if (g_bytes_sent >= g_expected) {
        break;
      }
    }
    EmitF(R"({"t":%llu,"ev":"pump","side":"%s","messages":%zu,"total":%llu,"buffered":%zu})",
          (unsigned long long)g_now, name_.c_str(), sent_here,
          (unsigned long long)g_bytes_sent,
          socket_->buffered_amount(StreamID(0)));
  }

  void SchedulePump() { ScheduleAt(g_now, [this]() { Pump(); }); }

  void SnapshotMetrics() {
    std::optional<dcsctp::Metrics> metrics = socket_->GetMetrics();
    if (!metrics.has_value()) {
      return;
    }
    EmitF(R"({"t":%llu,"ev":"m","side":"%s","cwnd":%zu,"srtt":%d,"rtxp":%zu,"unacked":%zu,"rwnd":%u,"tx":%zu,"rx":%zu,"buffered":%zu})",
          (unsigned long long)g_now, name_.c_str(), metrics->cwnd_bytes,
          metrics->srtt_ms, metrics->rtx_packets_count,
          metrics->unack_data_count, metrics->peer_rwnd_bytes,
          metrics->tx_packets_count, metrics->rx_packets_count,
          socket_->buffered_amount(StreamID(0)));
  }

  void Finish() {
    g_done = true;
    g_done_at = g_now;
    EmitF(R"({"t":%llu,"ev":"done","sent":%llu,"received":%llu,"ms":%llu})",
          (unsigned long long)g_now, (unsigned long long)g_bytes_sent,
          (unsigned long long)g_bytes_received,
          (unsigned long long)(g_done_at - g_transfer_start));
  }

  std::string name_;
  int side_id_;
  bool is_sender_ = false;
  bool connected_ = false;
  std::deque<std::vector<uint8_t>> kernel_queue_;
  std::unique_ptr<dcsctp::DcSctpSocketFactory> factory_;
  std::unique_ptr<dcsctp::DcSctpSocketInterface> socket_;
  SimNode* peer_ = nullptr;
};

DcSctpOptions MakeOptions() {
  DcSctpOptions options;
  if (g_cfg.chromium_options) {
    // media/sctp/dcsctp_transport.cc CreateDcSctpOptions overrides:
    options.max_timer_backoff_duration = dcsctp::DurationMs(3000);
    options.max_retransmissions = std::nullopt;
    options.max_init_retransmits = std::nullopt;
    options.per_stream_send_queue_limit = 16u * 1024 * 1024;
    options.max_send_buffer_size = std::numeric_limits<size_t>::max();
    options.enable_message_interleaving = g_cfg.interleaving;
    options.max_message_size = 256 * 1024;
  }
  if (g_cfg.delayed_ack_ms >= 0) {
    options.delayed_ack_max_timeout = dcsctp::DurationMs(g_cfg.delayed_ack_ms);
  }
  if (g_cfg.rto_min_ms >= 0) {
    options.rto_min = dcsctp::DurationMs(g_cfg.rto_min_ms);
  }
  options.cwnd_mtus_initial = g_cfg.cwnd_mtus;
  options.immediate_sack_under_cwnd_mtus = g_cfg.immediate_sack_under;
  options.max_burst = g_cfg.max_burst;
  return options;
}

int ParseArgs(int argc, char** argv) {
  auto need = [&](int i) -> const char* {
    if (i + 1 >= argc) {
      std::fprintf(stderr, "missing value for %s\n", argv[i]);
      std::exit(2);
    }
    return argv[i + 1];
  };
  for (int i = 1; i < argc; ++i) {
    std::string a = argv[i];
    if (a == "--mib") g_cfg.mib = std::strtoull(need(i++), nullptr, 10);
    else if (a == "--frame") g_cfg.frame = std::strtoull(need(i++), nullptr, 10);
    else if (a == "--delayed-ack-ms") g_cfg.delayed_ack_ms = std::atoi(need(i++));
    else if (a == "--rto-min-ms") g_cfg.rto_min_ms = std::atoi(need(i++));
    else if (a == "--cwnd-mtus") g_cfg.cwnd_mtus = std::strtoull(need(i++), nullptr, 10);
    else if (a == "--immediate-sack-under") g_cfg.immediate_sack_under = std::strtoull(need(i++), nullptr, 10);
    else if (a == "--max-burst") g_cfg.max_burst = std::atoi(need(i++));
    else if (a == "--interleaving") g_cfg.interleaving = true;
    else if (a == "--dcsctp-default-options") g_cfg.chromium_options = false;
    else if (a == "--delay-ms") g_cfg.delay_ms = std::strtoull(need(i++), nullptr, 10);
    else if (a == "--jitter-ms") g_cfg.jitter_ms = std::strtoull(need(i++), nullptr, 10);
    else if (a == "--loss-percent") g_cfg.loss_percent = std::atof(need(i++));
    else if (a == "--stall") {
      std::string spec = need(i++);
      auto colon = spec.find(':');
      uint64_t t = std::strtoull(spec.substr(0, colon).c_str(), nullptr, 10);
      uint64_t d = std::strtoull(spec.substr(colon + 1).c_str(), nullptr, 10);
      g_stalls.push_back({t, t + d, 0});
    } else if (a == "--stall-a" || a == "--stall-b") {
      std::string spec = need(i++);
      auto colon = spec.find(':');
      uint64_t t = std::strtoull(spec.substr(0, colon).c_str(), nullptr, 10);
      uint64_t d = std::strtoull(spec.substr(colon + 1).c_str(), nullptr, 10);
      g_stalls.push_back({t, t + d, a == "--stall-a" ? 1 : 2});
    } else if (a == "--stall-every") {
      // --stall-every side:period:duration — repeating one-sided stalls
      // modeling sustained network-thread starvation of one browser process.
      std::string spec = need(i++);
      auto c1 = spec.find(':');
      auto c2 = spec.find(':', c1 + 1);
      std::string side = spec.substr(0, c1);
      uint64_t period =
          std::strtoull(spec.substr(c1 + 1, c2 - c1 - 1).c_str(), nullptr, 10);
      uint64_t dur = std::strtoull(spec.substr(c2 + 1).c_str(), nullptr, 10);
      for (uint64_t t = 0; t < g_max_time_ms; t += period) {
        g_stalls.push_back({t, t + dur, side == "a" ? 1 : 2});
      }
    } else if (a == "--rx-buffer") {
      g_cfg.rx_buffer_packets = std::strtoull(need(i++), nullptr, 10);
    } else if (a == "--drop-first") {
      g_cfg.drop_first = std::strtoull(need(i++), nullptr, 10);
    } else if (a == "--pump-async") {
      g_cfg.pump_async = true;
    } else if (a == "--pump-latency-ms") {
      g_cfg.pump_latency_ms = std::strtoull(need(i++), nullptr, 10);
    } else if (a == "--seed") g_cfg.seed = std::strtoull(need(i++), nullptr, 10);
    else if (a == "--verbose") g_cfg.verbose = true;
    else if (a == "--out") g_out_path = need(i++);
    else if (a == "--tag") g_cfg.tag = need(i++);
    else {
      std::fprintf(stderr, "unknown arg %s\n", argv[i]);
      return 2;
    }
  }
  return 0;
}

void Run() {
  while (!g_queue.empty() && !g_done) {
    Event ev = g_queue.top();
    g_queue.pop();
    if (ev.time > g_max_time_ms) {
      EmitF(R"({"t":%llu,"ev":"timeout-wall"})",
            (unsigned long long)ev.time);
      break;
    }
    g_now = ev.time;
    ev.fn();
    ++g_events_run;
    static uint64_t snap = 0;
    if (++snap % 64 == 0) {
      g_sender->SnapshotMetrics();
    }
    if (g_events_run >= g_max_events) {
      EmitF(R"({"ev":"timeout-events"})");
      break;
    }
  }
}

}  // namespace

int main(int argc, char** argv) {
  if (int rc = ParseArgs(argc, argv); rc != 0) {
    return rc;
  }
  g_expected = g_cfg.mib * 1024 * 1024;
  g_rng.seed(g_cfg.seed);
  g_events = std::fopen(g_out_path.c_str(), "w");
  if (g_events == nullptr) {
    std::fprintf(stderr, "cannot open %s\n", g_out_path.c_str());
    return 2;
  }
  EmitF(R"({"ev":"config","tag":"%s","mib":%llu,"frame":%llu,"chromium_options":%d,"delayed_ack_ms":%d,"rto_min_ms":%d,"cwnd_mtus":%llu,"immediate_sack_under":%llu,"max_burst":%d,"interleaving":%d,"delay_ms":%llu,"jitter_ms":%llu,"loss_percent":%.3f,"rx_buffer":%llu,"drop_first":%llu,"seed":%llu,"pump_latency_ms":%llu,"stalls":%zu})",
        g_cfg.tag.c_str(), (unsigned long long)g_cfg.mib,
        (unsigned long long)g_cfg.frame, g_cfg.chromium_options ? 1 : 0,
        g_cfg.delayed_ack_ms, g_cfg.rto_min_ms,
        (unsigned long long)g_cfg.cwnd_mtus,
        (unsigned long long)g_cfg.immediate_sack_under, g_cfg.max_burst,
        g_cfg.interleaving ? 1 : 0, (unsigned long long)g_cfg.delay_ms,
        (unsigned long long)g_cfg.jitter_ms, g_cfg.loss_percent,
        (unsigned long long)g_cfg.rx_buffer_packets,
        (unsigned long long)g_cfg.drop_first,
        (unsigned long long)g_cfg.seed,
        (unsigned long long)g_cfg.pump_latency_ms, g_stalls.size());
  if (g_cfg.verbose) {
    webrtc::LoggingLevel() = webrtc::LS_VERBOSE;
    webrtc::LogSinkFile() = g_events;
  }

  DcSctpOptions options = MakeOptions();
  // Intentionally leaked: sockets must outlive all scheduled closures.
  SimNode* node_a = new SimNode("A", options, /*is_sender=*/true);
  SimNode* node_b = new SimNode("B", options, /*is_sender=*/false);
  node_a->peer_ = node_b;
  node_b->peer_ = node_a;
  g_sender = node_a;

  ScheduleAt(0, [node_a, node_b]() {
    node_a->Connect();
    g_transfer_start = g_now;
  });
  Run();

  g_sender->SnapshotMetrics();
  double rate = g_done && g_done_at > g_transfer_start
                    ? (static_cast<double>(g_cfg.mib) * 1000.0) /
                          static_cast<double>(g_done_at - g_transfer_start)
                    : 0.0;
  EmitF(R"({"ev":"summary","done":%d,"ms":%llu,"sent":%llu,"received":%llu,"expected":%llu,"mib_per_s":%.3f,"events":%llu})",
        g_done ? 1 : 0,
        (unsigned long long)(g_done ? g_done_at - g_transfer_start
                                    : g_max_time_ms),
        (unsigned long long)g_bytes_sent, (unsigned long long)g_bytes_received,
        (unsigned long long)g_expected, rate,
        (unsigned long long)g_events_run);
  std::fclose(g_events);
  return g_done && g_bytes_received == g_expected ? 0 : 1;
}
