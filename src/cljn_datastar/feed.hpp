#pragma once
// Video feeds. Free of libevent and jank, so that any native code can include
// it cheaply and call `cljn_datastar::publish` with bytes it already has.
#include <cstdint>
#include <functional>
#include <memory>
#include <mutex>
#include <string>
#include <unordered_map>
#include <vector>

namespace cljn_datastar {
// The newest frame of a video and who is watching. Unlike `send`, publishing
// never queues: the loop gives each viewer the newest frame once its previous
// one has been written out, so slow viewers skip frames and hold at most one.
struct feed {
  std::mutex m;
  std::shared_ptr<std::string const> latest; // a complete multipart part
  uint64_t seq = 0;
  bool closed = false;
  std::unordered_map<void *,std::function<void()>> viewers; // how to wake each
  void join(void *viewer, std::function<void()> wake) {
    std::lock_guard lock(m);
    viewers[viewer] = std::move(wake);
  }
  void leave(void *viewer) {
    std::lock_guard lock(m);
    viewers.erase(viewer);
  }
  void notify() {
    std::vector<std::function<void()>> all;
    {
      std::lock_guard lock(m);
      for (auto &[_,wake] : viewers) all.push_back(wake);
    }
    for (auto &wake : all) wake();
  }
};
constexpr char const *frame_boundary = "--frame\r\n";
// Built on first use and never destroyed: feeds may be opened while a cached
// jank module loads, when the constructors of its globals may not have run.
struct feed_table {
  std::mutex m;
  int64_t next = 0;
  std::unordered_map<int64_t,std::shared_ptr<feed>> open;
};
inline feed_table &feeds() {
  static auto *table = new feed_table;
  return *table;
}
inline std::shared_ptr<feed> find_feed(int64_t id) {
  auto &t = feeds();
  std::lock_guard lock(t.m);
  auto it = t.open.find(id);
  return it == t.open.end() ? nullptr : it->second;
}
inline int64_t open_feed() {
  auto &t = feeds();
  std::lock_guard lock(t.m);
  t.open[++t.next] = std::make_shared<feed>();
  return t.next;
}
inline bool publish(int64_t id, std::string const &type, std::string const &bytes) {
  auto f = find_feed(id);
  if (!f) return false;
  // End with the next boundary: browsers show a part only once they see it.
  auto part = std::make_shared<std::string>();
  part->reserve(bytes.size() + type.size() + 80);
  part->append("Content-Type: ").append(type).append("\r\nContent-Length: ")
    .append(std::to_string(bytes.size())).append("\r\n\r\n").append(bytes)
    .append("\r\n").append(frame_boundary);
  {
    std::lock_guard lock(f->m);
    f->latest = std::move(part);
    ++f->seq;
  }
  f->notify();
  return true;
}
inline int64_t viewers(int64_t id) {
  auto f = find_feed(id);
  if (!f) return 0;
  std::lock_guard lock(f->m);
  return int64_t(f->viewers.size());
}
inline bool close_feed(int64_t id) {
  std::shared_ptr<feed> f;
  {
    auto &t = feeds();
    std::lock_guard lock(t.m);
    auto it = t.open.find(id);
    if (it == t.open.end()) return false;
    f = std::move(it->second);
    t.open.erase(it);
  }
  { std::lock_guard lock(f->m); f->closed = true; }
  f->notify();
  return true;
}
}
