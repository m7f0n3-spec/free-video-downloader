import random
import threading
import time
import requests


class ProxyManager:

  def __init__(self, proxy_list, test_url='https://www.youtube.com', timeout=6):
    self.all_proxies = [p.strip() for p in proxy_list if p and p.strip()]
    self.working_proxies = list(self.all_proxies)
    self.test_url = test_url
    self.timeout = timeout
    self.lock = threading.Lock()
    self.index = 0

  def check_proxy(self, proxy):
    proxies = {'http': proxy, 'https': proxy}
    try:
      start = time.time()
      resp = requests.get(self.test_url, proxies=proxies, timeout=self.timeout)
      elapsed = time.time() - start
      if resp.status_code < 400 and elapsed <= self.timeout:
        return True
    except Exception:
      pass
    return False

  def refresh_working_proxies(self):
    alive = [p for p in self.all_proxies if self.check_proxy(p)]
    with self.lock:
      # ئەگەر هیچ پڕۆکسییەک تێپەڕ نەبوو، لیستە سەرەکییەکە بهێڵەرەوە تا کۆدەکە لە کار نەکەوێت
      self.working_proxies = alive if alive else list(self.all_proxies)
      self.index = 0
    return self.working_proxies

  def get_next_proxy(self):
    with self.lock:
      if not self.working_proxies:
        return None
      proxy = self.working_proxies[self.index % len(self.working_proxies)]
      self.index += 1
      return proxy

  def get_random_proxy(self):
    with self.lock:
      if not self.working_proxies:
        return None
      return random.choice(self.working_proxies)

  def mark_bad(self, proxy):
    with self.lock:
      if proxy in self.working_proxies and len(self.working_proxies) > 1:
        self.working_proxies.remove(proxy)