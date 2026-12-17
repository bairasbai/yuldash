"""Ссылка близкому переживает обрыв связи, не выдавая старую машину за свежую.

Исполняем именно встроенный JS страницы в Node VM: сеть, часы, DOM и Leaflet
подменены. Сервер, база и настоящий браузер этим проверкам не нужны.
"""
import ast
import json
from pathlib import Path
import shutil
import subprocess

import pytest


SHARE_SOURCE = Path(__file__).resolve().parents[1] / "app" / "routers" / "share.py"
NODE = shutil.which("node")


def _page_script(*, taxi_page=False):
    tree = ast.parse(SHARE_SOURCE.read_text(encoding="utf-8"))
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "_PAGE_HTML"
            for target in statement.targets
        ):
            page = ast.literal_eval(statement.value).replace(
                "__TAXI_SHARE__", json.dumps(taxi_page)
            )
            return page.split('<script nonce="__CSP_NONCE__">', 1)[1].split("</script>", 1)[0]
    raise AssertionError("Не найден исполняемый код страницы ссылки")


HARNESS = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const script = __PAGE_SCRIPT__;
const live = {
  kind: 'ride', status: 'onboard', passenger_first_name: 'Тест',
  phase_text: {ru: 'В пути', ba: 'Юлда'},
  from: {lat: 54, lng: 55, text: 'А'}, to: {lat: 55, lng: 56, text: 'Б'},
  car: {lat: 54.5, lng: 55.5},
};
const newRoute = {
  ...live, to: {lat: 56, lng: 57, text: 'В'}, car: {lat: 54.8, lng: 55.8},
};

function ok(body) { return {status: 200, body}; }

function page(responses) {
  let now = 1000000, timerId = 0, requests = 0, active = 0, maxActive = 0;
  const timers = new Map(), listeners = {}, nodes = {}, layers = new Set(), requestTimes = [];
  const document = {
    hidden: false, visibilityState: 'visible',
    getElementById(id) {
      return nodes[id] ||= {textContent: '', style: {}, classList: {add() {}, remove() {}}};
    },
    addEventListener(name, listener) { listeners[name] = listener; },
  };
  class AbortController {
    constructor() {
      this.abortListeners = [];
      const abortListeners = this.abortListeners;
      this.signal = {aborted: false, addEventListener(name, listener) {
        if (name === 'abort') abortListeners.push(listener);
      }};
    }
    abort() {
      if (this.signal.aborted) return;
      this.signal.aborted = true;
      this.abortListeners.forEach(listener => listener());
    }
  }
  let maps = 0;
  const map = {
    fitBounds() {}, removeLayer(layer) { layers.delete(layer); }, remove() { layers.clear(); },
  };
  const leaflet = {
    map: () => { maps++; return map; }, divIcon: (options) => options,
    marker: (position, options) => ({
      position, car: options.zIndexOffset === 1000,
      addTo() { layers.add(this); return this; }, setLatLng(next) { this.position = next; },
    }),
    tileLayer: () => ({addTo() {}}),
    polyline: (points) => ({
      points, addTo() { layers.add(this); return this; },
    }),
  };
  const navigator = {onLine: true};
  const sandbox = {
    document, navigator, L: leaflet, AbortController,
    location: {pathname: '/t/test-share-token'},
    window: {addEventListener(name, listener) { listeners[name] = listener; }},
    Date: class extends Date { static now() { return now; } },
    setTimeout(callback, delay) {
      const id = ++timerId; timers.set(id, {at: now + delay, callback}); return id;
    },
    clearTimeout(id) { timers.delete(id); },
    fetch(url, options) {
      assert.equal(url, '/t/test-share-token/state.json');
      assert.equal(options.cache, 'no-store');
      requests++; active++; maxActive = Math.max(maxActive, active);
      requestTimes.push(now - 1000000);
      const response = responses.shift() || {status: 200, body: live};
      response.signal = options.signal;
      return new Promise((resolve, reject) => {
        const fail = () => reject(new Error('Network unavailable'));
        if (response.hang) options.signal?.addEventListener('abort', fail);
        else if (response.error) fail();
        else {
          const reply = {
            status: response.status, ok: response.status >= 200 && response.status < 300,
            json() {
              if (response.badJson) return Promise.reject(new Error('Bad JSON'));
              if (response.deferJson) return new Promise(done => {
                response.releaseJson = () => done(response.body);
              });
              return Promise.resolve(response.body);
            },
          };
          // Результат уже в очереди браузера и может дойти после abort().
          if (response.deferFetch) response.releaseFetch = () => resolve(reply);
          else resolve(reply);
        }
      }).finally(() => active--);
    },
  };
  vm.runInNewContext(script, sandbox);
  async function flush() { for (let i = 0; i < 30; i++) await Promise.resolve(); }
  async function advance(ms) {
    const target = now + ms;
    for (let steps = 0; steps < 200; steps++) {
      const next = [...timers.entries()].filter(([, timer]) => timer.at <= target)
        .sort((a, b) => a[1].at - b[1].at)[0];
      if (!next) { now = target; await flush(); return; }
      timers.delete(next[0]); now = next[1].at; next[1].callback(); await flush();
    }
    throw new Error('Timer loop without a delay');
  }
  function event(name, properties = {}) { listeners[name]?.({type: name, ...properties}); }
  function visibility(hidden) {
    document.hidden = hidden; document.visibilityState = hidden ? 'hidden' : 'visible';
    event('visibilitychange');
  }
  return {
    flush, advance, event, visibility, nodes, navigator, requestTimes,
    suspend(ms) { now += ms; },
    get requests() { return requests; }, get maxActive() { return maxActive; },
    get maps() { return maps; },
    get endpoints() {
      return [...layers].filter(layer => layer.position && !layer.car).map(layer => Array.from(layer.position));
    },
    get lines() {
      return [...layers].filter(layer => layer.points).map(layer => Array.from(layer.points, p => Array.from(p)));
    },
    get carPositions() { return [...layers].filter(layer => layer.car).map(layer => Array.from(layer.position)); },
    get cars() { return [...layers].filter(layer => layer.car).length; },
  };
}

function assertMapCleared(p, reason) {
  assert.equal(p.nodes.route.textContent, '', reason);
  assert.equal(p.nodes.map.style.display, 'none', reason);
  assert.deepEqual(p.endpoints, [], reason);
  assert.deepEqual(p.lines, [], reason);
  assert.equal(p.cars, 0, reason);
}

const tests = {
  async taxi_pause_clears_route_before_any_async_work() {
    const pauses = {
      offline: p => { p.navigator.onLine = false; p.event('offline'); },
      hidden: p => p.visibility(true),
      pagehide: p => p.event('pagehide', {persisted: true}),
    };
    for (const [name, pause] of Object.entries(pauses)) {
      const p = page([ok(live)]);
      await p.flush();
      assert.equal(p.nodes.route.textContent, 'А → Б');
      assert.deepEqual(p.carPositions, [[54.5, 55.5]]);
      pause(p);
      assertMapCleared(p, `Маршрут очищается синхронно при ${name}`);
      await p.advance(30000);
      assert.equal(p.requests, 1, `Опрос приостановлен при ${name}`);
    }
  },
  async taxi_hidden_late_http_success_cannot_restore_route() {
    const old = {...ok(live), deferFetch: true};
    const fresh = {...ok(newRoute), deferFetch: true};
    const p = page([ok(live), old, fresh]);
    await p.flush(); await p.advance(5000);
    p.visibility(true);
    old.releaseFetch(); await p.flush();
    assertMapCleared(p, 'Опоздавший HTTP 200 не возвращает маршрут в скрытой вкладке');
    assert.equal(p.maps, 1);
    assert.equal(p.requests, 2);

    p.visibility(false); await p.advance(0);
    assert.equal(p.requests, 3, 'При возврате вкладка сразу запрашивает свежее состояние');
    assertMapCleared(p, 'До ответа на свежий запрос карта скрыта');
    fresh.releaseFetch(); await p.flush();
    assert.equal(p.nodes.route.textContent, 'А → В');
    assert.equal(p.nodes.map.style.display, '');
    assert.deepEqual(p.carPositions, [[54.8, 55.8]]);
    assert.equal(p.maxActive, 1);
  },
  async taxi_offline_late_json_cannot_restore_route_after_reconnect() {
    const old = {...ok(live), deferJson: true};
    const fresh = {...ok(newRoute), deferFetch: true};
    const p = page([ok(live), old, fresh]);
    await p.flush(); await p.advance(5000);
    assert.equal(typeof old.releaseJson, 'function', 'HTTP 200 получен, чтение JSON ещё идёт');
    p.navigator.onLine = false; p.event('offline');
    p.navigator.onLine = true; p.event('online');
    old.releaseJson(); await p.flush(); await p.advance(0);
    assertMapCleared(p, 'JSON старого запроса не возвращает маршрут после восстановления сети');
    assert.equal(p.maps, 1);
    assert.equal(p.requests, 3);
    fresh.releaseFetch(); await p.flush();
    assert.equal(p.nodes.route.textContent, 'А → В');
    assert.deepEqual(p.carPositions, [[54.8, 55.8]]);
  },
  async taxi_page_restore_waits_for_fresh_route() {
    const fresh = {...ok(newRoute), deferFetch: true};
    const p = page([ok(live), fresh]);
    await p.flush();
    p.event('pagehide', {persisted: true});
    p.event('pageshow', {persisted: true});
    await p.advance(0);
    assertMapCleared(p, 'Возвращённая из истории страница ждёт свежих данных');
    assert.equal(p.requests, 2);
    fresh.releaseFetch(); await p.flush();
    assert.equal(p.nodes.route.textContent, 'А → В');
    assert.deepEqual(p.carPositions, [[54.8, 55.8]]);
  },
  async taxi_expired_route_rejects_late_json() {
    const old = {...ok(live), deferJson: true};
    const fresh = {...ok(newRoute), deferFetch: true};
    const p = page([ok(live), old, fresh]);
    await p.flush(); await p.advance(14999);
    assert.deepEqual(p.carPositions, [[54.5, 55.5]]);
    assert.equal(typeof old.releaseJson, 'function');
    await p.advance(1);
    assertMapCleared(p, 'Через 15 секунд скрывается весь маршрут такси');
    await p.advance(5000);
    assert.equal(p.requests, 3, 'Свежий запрос начинается, пока старый JSON ещё не дочитан');
    old.releaseJson(); await p.flush();
    assertMapCleared(p, 'Задержанный JSON не возвращает маршрут после таймера свежести');
    assert.equal(p.maps, 1);
    fresh.releaseFetch(); await p.flush();
    assert.equal(p.nodes.route.textContent, 'А → В');
    assert.deepEqual(p.carPositions, [[54.8, 55.8]]);
  },
  async taxi_discards_json_when_clock_passes_deadline_before_timer_callback() {
    for (const initiallyVisible of [true, false]) {
      const old = {...ok(live), deferJson: true};
      const fresh = {...ok(newRoute), deferFetch: true};
      const p = page(initiallyVisible ? [ok(live), old, fresh] : [old, fresh]);
      await p.flush();
      if (initiallyVisible) await p.advance(5000);
      assert.equal(typeof old.releaseJson, 'function');
      p.suspend(initiallyVisible ? 10001 : 15001);
      old.releaseJson(); await p.flush();
      assertMapCleared(p, 'Срок уже истёк, хотя браузер ещё не выполнил таймер');
      await p.advance(5000);
      fresh.releaseFetch(); await p.flush();
      assert.equal(p.nodes.route.textContent, 'А → В');
    }
  },
  async taxi_received_revocation_is_terminal_when_hidden() {
    const revoked = {status: 404, deferFetch: true};
    const p = page([ok(live), revoked]);
    await p.flush(); await p.advance(5000);
    revoked.releaseFetch();
    p.visibility(true);
    await p.flush();
    assert.equal(p.nodes.err.style.display, 'flex', 'Уже полученный 404 отзывает ссылку и в фоне');
    assert.equal(p.nodes.route.textContent, '');
    assert.equal(p.nodes.map.style.display, 'none');
    p.visibility(false); p.event('online'); p.event('pageshow', {persisted: true});
    await p.advance(60000);
    assert.equal(p.requests, 2, 'После отзыва опрос не возобновляется');
    assert.equal(p.nodes.err.style.display, 'flex');
  },
  async taxi_revocation_from_an_aborted_request_stops_the_current_request() {
    const revoked = {status: 404, deferFetch: true};
    const fresh = {...ok(newRoute), deferFetch: true};
    const p = page([ok(live), revoked, fresh]);
    await p.flush(); await p.advance(5000);
    p.visibility(true); p.visibility(false); await p.flush(); await p.advance(0);
    assert.equal(p.requests, 3);
    revoked.releaseFetch(); await p.flush();
    assert.equal(p.nodes.err.style.display, 'flex');
    assert.equal(fresh.signal.aborted, true);
    fresh.releaseFetch(); await p.flush();
    await p.advance(60000);
    assertMapCleared(p, 'Последующий HTTP 200 не отменяет уже полученный отзыв');
    assert.equal(p.requests, 3);
  },
  async taxi_search_clears_map_until_new_route_is_available() {
    const searchPhase = {ru: 'Ищем машину…', ba: 'Машина эҙләйбеҙ…'};
    for (const search of [
      {...live, status: 'search', phase_text: searchPhase},
      {...live, status: 'search', phase_text: searchPhase, from: {}, to: {}, car: null},
    ]) {
      const p = page([ok(live), ok(search), ok(newRoute), ok(newRoute)]);
      await p.flush();
      assert.deepEqual(p.endpoints, [[54, 55], [55, 56]]);
      await p.advance(5000);
      assertMapCleared(p, 'В поиске карта скрыта даже с координатами прошлого маршрута');
      assert.match(p.nodes.title.textContent, /Ищем машину/);
      await p.advance(5000);
      assert.equal(p.nodes.route.textContent, 'А → В');
      assert.equal(p.nodes.map.style.display, '');
      assert.deepEqual(p.endpoints, [[54, 55], [56, 57]]);
      assert.deepEqual(p.lines, [[[54, 55], [56, 57]]]);
      assert.deepEqual(p.carPositions, [[54.8, 55.8]]);
      await p.advance(5000);
      assert.equal(p.maps, 2, 'Повтор тех же координат не пересоздаёт карту');
    }
  },
  async taxi_new_destination_redraws_an_active_map() {
    const p = page([ok(live), ok(newRoute), ok(newRoute)]);
    await p.flush();
    assert.deepEqual(p.endpoints, [[54, 55], [55, 56]]);
    await p.advance(5000);
    assert.equal(p.nodes.route.textContent, 'А → В');
    assert.deepEqual(p.endpoints, [[54, 55], [56, 57]]);
    assert.deepEqual(p.lines, [[[54, 55], [56, 57]]]);
    await p.advance(5000);
    assert.equal(p.maps, 2);
    assert.deepEqual(p.carPositions, [[54.8, 55.8]]);
  },
  async repeated_network_failures_recover() {
    const p = page([...Array.from({length: 6}, () => ({error: true})), {status: 200, body: live}]);
    await p.flush(); await p.advance(180000);
    assert.ok(p.requests >= 7, 'После пятой ошибки обновления не должны останавливаться');
    assert.deepEqual(p.requestTimes.slice(0, 7), [0, 5000, 15000, 35000, 65000, 95000, 125000]);
    assert.equal(p.nodes.err.style.display, 'none'); assert.equal(p.cars, 1);
  },
  async server_errors_recover() {
    const p = page([...Array.from({length: 6}, () => ({status: 503})), {status: 200, body: live}]);
    await p.flush(); await p.advance(180000);
    assert.ok(p.requests >= 7, 'Временные 5xx не отзывают ссылку');
    assert.equal(p.nodes.err.style.display, 'none'); assert.equal(p.cars, 1);
  },
  async permanent_errors_stop_and_hide_coordinates() {
    for (const status of [401, 403, 404, 410]) {
      const p = page([{status: 200, body: live}, {status}]);
      await p.flush(); assert.equal(p.cars, 1); await p.advance(5000);
      assert.equal(p.nodes.err.style.display, 'flex');
      assert.equal(p.nodes.map.style.display, 'none'); assert.equal(p.cars, 0);
      p.event('online'); p.visibility(true); p.visibility(false); await p.advance(180000);
      assert.equal(p.requests, 2, 'Отозванную ссылку нельзя возобновить событием браузера');
    }
  },
  async stale_car_is_hidden_during_failure() {
    const p = page([{status: 200, body: live}, {error: true}]);
    await p.flush(); assert.equal(p.cars, 1); await p.advance(5000);
    assert.equal(p.cars, 0, 'Последняя точка не должна выглядеть свежей без связи');
    assert.match(p.nodes.foot.textContent, /устарели/);
    assert.match(p.nodes.foot.textContent, /иҫкерҙе/);
    await p.advance(5000); assert.equal(p.cars, 1);
    assert.match(p.nodes.foot.textContent, /Обновляется/);
  },
  async hanging_request_expires_without_overlap() {
    const p = page([{hang: true}, {status: 200, body: live}]);
    await p.flush();
    for (let i = 0; i < 5; i++) { p.event('online'); p.visibility(true); p.visibility(false); }
    assert.equal(p.requests, 1); await p.advance(40000);
    assert.ok(p.requests >= 2, 'Зависший запрос должен завершиться по сроку');
    assert.equal(p.maxActive, 1, 'Запросы не накладываются'); assert.equal(p.cars, 1);
  },
  async hung_refresh_does_not_leave_a_fresh_car() {
    const p = page([{status: 200, body: live}, {hang: true}]);
    await p.flush(); await p.advance(15000);
    assert.equal(p.cars, 0, 'Давняя точка скрывается, даже пока новый запрос завис');
    assert.match(p.nodes.foot.textContent, /устарели/);
    await p.advance(20000); assert.equal(p.cars, 1); assert.equal(p.maxActive, 1);
  },
  async browser_events_resume_polling() {
    const p = page([{error: true}, {status: 200, body: live}]);
    await p.flush(); p.event('online'); await p.advance(0);
    assert.equal(p.requests, 2, 'Возврат сети немедленно возобновляет обновление');
    p.visibility(true); const count = p.requests; await p.advance(60000);
    assert.equal(p.requests, count, 'Скрытая вкладка не опрашивает сервер');
    p.visibility(false); await p.advance(0);
    assert.equal(p.requests, count + 1, 'Открытая вновь вкладка запрашивает свежие данные');
    assert.equal(p.maxActive, 1);
  },
  async offline_waits_for_network_without_requests() {
    const p = page([{status: 200, body: live}]);
    await p.flush(); p.navigator.onLine = false; p.event('offline');
    assert.equal(p.cars, 0); await p.advance(120000); assert.equal(p.requests, 1);
    p.navigator.onLine = true; p.event('online'); await p.flush();
    assert.equal(p.requests, 2); assert.equal(p.cars, 1);
  },
  async suspended_tab_hides_stale_car_before_refresh_finishes() {
    const p = page([{status: 200, body: live}, {hang: true}]);
    await p.flush(); p.visibility(true); p.suspend(60000); p.visibility(false);
    assert.equal(p.cars, 0, 'Возврат вкладки сначала скрывает устаревшую точку');
    await p.flush(); assert.equal(p.requests, 2); assert.equal(p.maxActive, 1);
    await p.advance(25000); assert.equal(p.cars, 1);
  },
  async invalid_response_is_temporary() {
    const p = page([{status: 200, badJson: true}, {status: 200, body: live}]);
    await p.flush(); await p.advance(5000);
    assert.equal(p.requests, 2); assert.equal(p.cars, 1);
    assert.equal(p.nodes.err.style.display, 'none');
  },
  async finished_trip_stays_finished_after_recovery() {
    const finished = {status: 'finished', phase_text: {ru: 'Поездка завершена', ba: 'Сәфәр тамамланды'}};
    const p = page([{status: 200, body: live}, {error: true}, {status: 200, body: finished}]);
    await p.flush(); await p.advance(10000);
    assert.equal(p.nodes.done.style.display, 'flex'); assert.equal(p.nodes.map.style.display, 'none');
    assert.equal(p.cars, 0); const count = p.requests;
    p.event('online'); p.visibility(true); p.visibility(false); await p.advance(180000);
    assert.equal(p.requests, count); assert.equal(p.nodes.foot.style.display, 'none');
  },
};
tests[__SCENARIO__]().then(() => console.log('PASS')).catch(error => {
  console.error(error.message); process.exitCode = 1;
});
"""

TAXI_SCENARIOS = (
    "taxi_pause_clears_route_before_any_async_work",
    "taxi_hidden_late_http_success_cannot_restore_route",
    "taxi_offline_late_json_cannot_restore_route_after_reconnect",
    "taxi_page_restore_waits_for_fresh_route",
    "taxi_expired_route_rejects_late_json",
    "taxi_discards_json_when_clock_passes_deadline_before_timer_callback",
    "taxi_received_revocation_is_terminal_when_hidden",
    "taxi_revocation_from_an_aborted_request_stops_the_current_request",
    "taxi_search_clears_map_until_new_route_is_available",
    "taxi_new_destination_redraws_an_active_map",
)

SCENARIOS = (
    "repeated_network_failures_recover",
    "server_errors_recover",
    "permanent_errors_stop_and_hide_coordinates",
    "stale_car_is_hidden_during_failure",
    "hanging_request_expires_without_overlap",
    "hung_refresh_does_not_leave_a_fresh_car",
    "browser_events_resume_polling",
    "offline_waits_for_network_without_requests",
    "suspended_tab_hides_stale_car_before_refresh_finishes",
    "invalid_response_is_temporary",
    "finished_trip_stays_finished_after_recovery",
    *TAXI_SCENARIOS,
)


@pytest.mark.skipif(NODE is None, reason="Для исполнения JS публичной страницы нужен Node.js")
@pytest.mark.parametrize("scenario", SCENARIOS)
def test_share_network_recovery(scenario):
    script = _page_script(taxi_page=scenario in TAXI_SCENARIOS)
    code = HARNESS.replace("__PAGE_SCRIPT__", json.dumps(script)).replace(
        "__SCENARIO__", json.dumps(scenario)
    )
    result = subprocess.run([NODE, "-"], input=code, capture_output=True, text=True, timeout=10,
                            encoding="utf-8")
    assert result.returncode == 0, f"{scenario}: {result.stderr.strip()}"
    assert result.stdout.strip() == "PASS", f"{scenario}: сценарий не завершился"


if __name__ == "__main__":
    # Локальный запуск без pytest/conftest: не поднимает БД даже для окружения тестов.
    for scenario in SCENARIOS:
        test_share_network_recovery(scenario)
    print(f"{len(SCENARIOS)} JS-сценариев прошли")
