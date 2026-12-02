// =====================================================================
//  PŁYNNY JOG – ruch ciągły, dopóki przycisk w aplikacji jest wciśnięty
// =====================================================================
//  Protokół (jedna wiadomość w jednym nawiasie, bez <#> na końcu):
//    <J{"a":0,"d":1,"v":20.0,"m":150.0,"c":[x,y,z]}>   start
//        a – oś (0=X, 1=Y, 2=Z), d – kierunek (+1/-1), v – prędkość [mm/s]
//        m – maks. droga [mm] policzona w aplikacji (zasięg + kolizje)
//        c – aktualna pozycja kołnierza (bez TCP), tak jak w ruchu '2'
//    <J{"d":1}>   keepalive – aplikacja wysyła co ~100 ms, póki przycisk wciśnięty
//    <J{"d":0}>   stop
//  Brak keepalive przez JOG_WATCHDOG_MS = stop (np. zerwane Bluetooth).
//
//  Jak to działa:
//   * Timer3 (10 kHz) generuje kroki w przerwaniu – niezależnie od pętli.
//   * Co 20 ms pętla przesuwa zadany punkt XYZ o v*dt (z rampą przyspieszenia),
//     liczy kinematykę odwrotną i wylicza cel każdego silnika w krokach (z ułamkiem).
//   * Prędkość silnika = zmiana celu / dt (feedforward) + mała korekta błędu,
//     więc kroki są rozłożone równo, nawet gdy na cykl wypada 1-2 kroki.
//   * Przerwanie nie pozwala przejechać granicy = cel + jeden cykl zapasu.
// =====================================================================

#include <util/delay.h>

#define JOG_TICK_HZ          10000UL   // częstotliwość przerwania krokowego
#define JOG_CTRL_PERIOD_US   20000UL   // okres regulatora [us]
#define JOG_TELEMETRY_EVERY  3         // co ile cykli regulatora wysyłać enkodery (3*20ms = 60ms)
#define JOG_ACCEL            200.0     // przyspieszenie kartezjańskie [mm/s^2]
#define JOG_MAX_SPEED        100.0     // górny limit prędkości [mm/s]
#define JOG_WATCHDOG_MS      400       // brak keepalive dłużej niż to -> hamowanie
#define JOG_MAX_STEP_RATE    4000.0    // limit [kroki/s] na silnik
#define JOG_KP               0.5       // ZMIANA: jaką część zaległości silnik nadrabia w jednym cyklu
#define JOG_STEPS_PER_DEG    (16.0 * 3.0 / 1.8)   // mikrokrok 16, przekładnia 3, 1.8°/krok – jak w calculateSteps()

volatile long     jog_pos[3];   // pozycja silnika [kroki] liczona od startu joga
volatile long     jog_tgt[3];   // granica, której przerwanie nie przekroczy [kroki]
volatile uint16_t jog_rate[3];  // prędkość: ułamek kroku na tick w formacie Q16
volatile uint16_t jog_acc[3];   // akumulator fazy (DDA)
volatile int8_t   jog_dir[3];   // +1 / -1
float             jog_prev_f[3]; // ZMIANA: cel z poprzedniego cyklu [kroki, z ułamkiem]

// ---------- generator kroków (Timer3) ----------
ISR(TIMER3_COMPA_vect) {
  uint8_t mask = 0;
  for (uint8_t i = 0; i < 3; i++) {
    if (jog_pos[i] == jog_tgt[i]) continue;      // na granicy – czeka na nowy cel
    uint16_t before = jog_acc[i];
    jog_acc[i] += jog_rate[i];
    if (jog_acc[i] < before) {                    // przepełnienie akumulatora = czas na krok
      mask |= (1 << i);
      jog_pos[i] += jog_dir[i];
    }
  }
  if (mask) {
    if (mask & 1) X_STEP_HIGH
    if (mask & 2) Y_STEP_HIGH
    if (mask & 4) Z_STEP_HIGH
    _delay_us(2);                                 // DRV8825 wymaga min. 1.9 us impulsu STEP
    X_STEP_LOW
    Y_STEP_LOW
    Z_STEP_LOW
  }
}

void jogTimerStart() {
  noInterrupts();
  TCCR3A = 0;
  TCCR3B = 0;
  TCNT3  = 0;
  OCR3A  = (F_CPU / 8 / JOG_TICK_HZ) - 1;        // 16 MHz / 8 / 10 kHz - 1 = 199
  TCCR3B = (1 << WGM32) | (1 << CS31);           // CTC, preskaler 8
  TIMSK3 |= (1 << OCIE3A);
  interrupts();
}

void jogTimerStop() {
  noInterrupts();
  TIMSK3 &= ~(1 << OCIE3A);
  TCCR3B = 0;
  interrupts();
}

// kierunek: ta sama konwencja co w prepareMovement() – dodatnie kroki = DIR LOW
void jogSetDir(uint8_t i, int8_t dir) {
  steppers[i].dirFunc(dir > 0 ? LOW : HIGH);
}

// ZMIANA: cała funkcja
// tgt_f – gdzie silnik ma być na koniec tego cyklu [kroki, z ułamkiem]
void jogUpdateTargets(const float tgt_f[3], float dt) {
  for (uint8_t i = 0; i < 3; i++) {
    float vel = (tgt_f[i] - jog_prev_f[i]) / dt;          // planowana prędkość [kroki/s] – gładka

    noInterrupts();                                         // odczyt pozycji, kierunek i granica muszą być spójne
    long pos = jog_pos[i];
    float err = jog_prev_f[i] - (float)pos;                 // o ile silnik jest za planem
    float rate = vel + JOG_KP * err / dt;
    int8_t dir = (rate >= 0) ? 1 : -1;
    rate = fabs(rate);
    if (rate > JOG_MAX_STEP_RATE) rate = JOG_MAX_STEP_RATE;

    // granica = cel + jeden cykl zapasu, żeby spóźnienie pętli nie zatrzymywało silnika
    long lim = lround(tgt_f[i] + (tgt_f[i] - jog_prev_f[i]));
    if (dir > 0 && lim < pos) lim = pos;                    // granica musi leżeć po stronie ruchu,
    if (dir < 0 && lim > pos) lim = pos;                    // inaczej silnik by jej nigdy nie trafił

    if (dir != jog_dir[i]) {
      jog_dir[i] = dir;
      jogSetDir(i, dir);
    }
    jog_tgt[i]  = lim;
    jog_rate[i] = (uint16_t)(rate * 65536.0 / JOG_TICK_HZ);
    interrupts();

    jog_prev_f[i] = tgt_f[i];
  }
}

bool jogTargetsReached() {
  bool reached = true;
  noInterrupts();
  for (uint8_t i = 0; i < 3; i++)
    if (jog_pos[i] != jog_tgt[i]) reached = false;
  interrupts();
  return reached;
}

// ---------- główna funkcja trybu JOG ----------
// json – treść wiadomości po literze 'J', np. {"a":0,"d":1,...}
void jogMode(char* json) {
  if (deserializeJson(doc_rx, json)) return;
  int d = doc_rx["d"] | 0;
  // keepalive/stop, który przyszedł już po zakończeniu joga – ignoruj
  if (d == 0 || !doc_rx.containsKey("c")) return;

  uint8_t axis = doc_rx["a"] | 0;
  if (axis > 2) return;
  int8_t sign = (d > 0) ? 1 : -1;
  float v_max = doc_rx["v"] | 10.0;
  v_max = constrain(v_max, 1.0, JOG_MAX_SPEED);
  float travel_max = doc_rx["m"] | 0.0;

  float p0[3];
  p0[0] = doc_rx["c"][0];
  p0[1] = doc_rx["c"][1];
  p0[2] = doc_rx["c"][2];

  float fi0[3];
  if (travel_max <= 0 || !inverse_kin.calculations(p0, fi0)) return;

  // wyzeruj generator kroków
  noInterrupts();
  for (uint8_t i = 0; i < 3; i++) {
    jog_pos[i] = 0; jog_tgt[i] = 0; jog_rate[i] = 0; jog_acc[i] = 0; jog_dir[i] = 1;
    jog_prev_f[i] = 0;                            // ZMIANA
  }
  interrupts();
  for (uint8_t i = 0; i < 3; i++) jogSetDir(i, 1);

  showOnScreen("JOG...");
  jogTimerStart();

  const float dt = JOG_CTRL_PERIOD_US / 1000000.0;
  float v = 0;          // aktualna prędkość [mm/s]
  float s = 0;          // przebyta droga [mm]
  bool stopping = false;
  unsigned long last_keepalive = millis();
  unsigned long next_ctrl = micros();
  uint8_t telemetry_cnt = 0;

  while (true) {
    // 1) komunikacja – nieblokująco
    recvWithStartEndMarkers();
    if (newData) {
      newData = false;
      if (receivedChars[0] == 'J') {
        if (!deserializeJson(doc_rx, receivedChars + 1) && (int)(doc_rx["d"] | 0) != 0)
          last_keepalive = millis();
        else
          stopping = true;                        // <J{"d":0}> albo uszkodzona wiadomość
      }
      else if (receivedChars[0] != '#') {
        stopping = true;                          // inna komenda w trakcie joga – dla bezpieczeństwa stop
      }
      memset(receivedChars, 0, sizeof(receivedChars));
    }
    if (millis() - last_keepalive > JOG_WATCHDOG_MS) stopping = true;

    // 2) regulator co 20 ms
    if ((long)(micros() - next_ctrl) < 0) continue;
    next_ctrl += JOG_CTRL_PERIOD_US;

    float v_target = stopping ? 0 : v_max;
    float remaining = travel_max - s;
    if (v * v / (2 * JOG_ACCEL) + v * dt >= remaining) v_target = 0;   // hamuj tak, żeby stanąć przed granicą

    float dv = JOG_ACCEL * dt;
    if (v < v_target) v = fminf(v + dv, v_target);
    else              v = fmaxf(v - dv, v_target);

    float s_next = fminf(s + v * dt, travel_max);
    float p[3] = {p0[0], p0[1], p0[2]};
    p[axis] += sign * s_next;

    float fi[3];
    if (inverse_kin.calculations(p, fi)) {
      s = s_next;
      float tgt[3];                               // ZMIANA: cel z ułamkiem, bez zaokrąglania
      for (uint8_t i = 0; i < 3; i++) tgt[i] = (fi[i] - fi0[i]) * JOG_STEPS_PER_DEG;
      jogUpdateTargets(tgt, dt);
    }
    else {
      v = 0;                                      // poza zasięgiem – stop w miejscu
      v_target = 0;
      stopping = true;
      float hold[3] = {jog_prev_f[0], jog_prev_f[1], jog_prev_f[2]};   // ZMIANA: trzymaj ostatni dobry cel
      jogUpdateTargets(hold, dt);
    }

    // 3) koniec: prędkość 0, nie ma po co przyspieszać, silniki na miejscu
    if (v == 0 && v_target == 0 && jogTargetsReached()) break;

    // 4) telemetria – aplikacja dostaje kąty i dzięki temu wysyła keepalive
    if (++telemetry_cnt >= JOG_TELEMETRY_EVERY) {
      telemetry_cnt = 0;
      readEncoders();                             // potrzebne też do liczenia obrotów enkoderów
      sendEncodersData();
    }
  }

  jogTimerStop();
  noInterrupts();
  for (uint8_t i = 0; i < 3; i++) jog_rate[i] = 0;
  interrupts();
  readEncoders();
  sendEncodersData();
  showOnScreen("Waiting for\ncommand...");
}