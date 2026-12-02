""" Sterowanie robotem Delta padem (Cobra QSP416 / pady w stylu PS4).

Pad nie ma własnego protokołu – "udaje" przyciski X+/X-/Y+/... z continuousjog.py,
więc działa tak samo jak płynny jog myszką:
  * online  – ta sama komenda <J{...}> + keepalive do Arduino (jog.ino bez zmian),
  * offline – ruch modelu 3D (dobre do testów bez robota).

Mapowanie (sprawdzone w pad_test.py):
  lewa gałka  prawo/lewo -> X+ / X-   (oś pada 0)
  lewa gałka  góra/dół   -> Y+ / Y-   (oś pada 1, odwrócona)
  prawa gałka góra/dół   -> Z+ / Z-   (oś pada 3, odwrócona)
  L1 (przycisk 9) lub R1 (przycisk 10) trzymany -> zezwolenie na ruch; puszczenie obu = stop
  zielony (przycisk 0)   -> otwórz/zamknij chwytak (jak przycisk "Gripper")

Ograniczenia pierwszej wersji (wynikają z jog.ino):
  * naraz jedzie tylko jedna oś – wygrywa ta gałka/kierunek, który jest wychylony najmocniej,
  * prędkość bierze się z pola "Velocity" w aplikacji, wychylenie gałki tylko włącza ruch.
"""
import os
import time

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
# okno ma Tkinter, nie pygame – bez tego SDL mógłby ignorować pada, gdy "nie ma fokusu"
os.environ.setdefault("SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", "1")
import pygame

POLL_MS = 20              # co ile odczytywać pada
START_THRESHOLD = 0.5     # wychylenie, od którego rusza jog
STOP_THRESHOLD = 0.3      # wychylenie, poniżej którego jog staje (histereza – brak "drgania")
FIRMWARE_ACCEL = 200.0    # [mm/s^2] JOG_ACCEL z jog.ino – potrzebne do czasu hamowania
SETTLE_EXTRA_S = 0.3      # zapas po hamowaniu, zanim wyślemy nowy start
DEADMAN_BUTTONS = (9, 10) # L1, R1 – robot jedzie tylko, gdy co najmniej jeden jest trzymany; () = wyłączone
GRIPPER_BUTTON = 0        # zielony – otwórz/zamknij chwytak

# (oś pada, oś robota, odwrócić?) – jeśli robot jedzie w złą stronę, zmień True/False
STICK_MAP = [
    (0, "x", False),
    (1, "y", True),
    (3, "z", True),
]


class GamepadJog:

    def __init__(self, gui, continuous_jog):
        self.gui = gui
        self.cj = continuous_jog
        self.pads = {}             # instance_id -> Joystick; otwieramy KAŻDE urządzenie, które się pojawi
        self.pad = None            # pad, którym sterujemy (pierwszy z listy)
        self.current = None        # (oś robota, kierunek) obsługiwany teraz przez pada
        self.ready_at = 0.0        # przed tym czasem nie startujemy (Arduino jeszcze hamuje)
        self.gripper_was_pressed = False

        pygame.init()
        pygame.joystick.init()
        # Zdarzenia osi/przycisków nie są potrzebne – stan czytamy bezpośrednio z pada.
        # Wyłączenie ich omija błąd pygame (KeyError przy zdarzeniach z nieotwartego urządzenia).
        pygame.event.set_blocked(None)
        pygame.event.set_allowed([pygame.JOYDEVICEADDED, pygame.JOYDEVICEREMOVED])
        print("Gamepad: czekam na pada...")

        self.gui.root.after(POLL_MS, self.poll)

    # ---------- połączenie ----------
    def handleDeviceEvents(self):
        try:
            events = pygame.event.get()
        except (SystemError, KeyError) as e:
            print(f"Gamepad: pominięto uszkodzone zdarzenie pygame ({e!r})")
            return
        for event in events:
            if event.type == pygame.JOYDEVICEADDED:
                joy = pygame.joystick.Joystick(event.device_index)
                joy.init()
                self.pads[joy.get_instance_id()] = joy
                print(f"Gamepad: wykryto {joy.get_name()} (id {joy.get_instance_id()})")
            elif event.type == pygame.JOYDEVICEREMOVED:
                self.pads.pop(event.instance_id, None)
                print(f"Gamepad: urządzenie odłączone (id {event.instance_id})")

        # wybierz pada: zostań przy obecnym, jeśli nadal jest podłączony
        if self.pad is not None and self.pad.get_instance_id() not in self.pads:
            print("Gamepad: pad odłączony – zatrzymuję jog.")
            self.releaseJog()
            self.pad = None
        if self.pad is None and self.pads:
            self.pad = next(iter(self.pads.values()))
            self.gripper_was_pressed = bool(self.pad.get_button(GRIPPER_BUTTON))
            print(f"Gamepad: steruję padem {self.pad.get_name()}")

    # ---------- pętla ----------
    def poll(self):
        try:
            self.handleDeviceEvents()
            if self.pad is not None:
                self.handleGripper()
                want = self.readStick()
                if self.current is not None:
                    if want != self.current:
                        self.releaseJog()
                elif want is not None and self.canStart():
                    self.startJog(want)
        except Exception as e:
            # cokolwiek pójdzie nie tak – najpierw zatrzymaj robota, pętla działa dalej
            print(f"Gamepad: błąd {e!r} – zatrzymuję jog.")
            self.releaseJog()
        finally:
            self.gui.root.after(POLL_MS, self.poll)

    def handleGripper(self):
        """ Zielony przycisk: reaguje tylko na moment wciśnięcia (zbocze narastające). """
        pressed = bool(self.pad.get_button(GRIPPER_BUTTON))
        if pressed and not self.gripper_was_pressed:
            self.gui.setSendGripper()       # to samo co przycisk "Gripper" w aplikacji
        self.gripper_was_pressed = pressed

    def readStick(self):
        """ Zwraca (oś, kierunek) do jazdy albo None. Kierunek jak w continuousjog: 0 = plus, 1 = minus. """
        if DEADMAN_BUTTONS and not any(self.pad.get_button(b) for b in DEADMAN_BUTTONS):
            return None                 # puszczone L1 i R1 = stop
        values = {}
        for pad_axis, robot_axis, invert in STICK_MAP:
            value = self.pad.get_axis(pad_axis)
            values[robot_axis] = -value if invert else value

        # trwa jazda – trzymaj ją, dopóki gałka jest wychylona w tę samą stronę
        if self.current is not None:
            axis, direction = self.current
            value = values[axis] if direction == 0 else -values[axis]
            return self.current if value > STOP_THRESHOLD else None

        # brak jazdy – wybierz najmocniej wychyloną oś
        axis = max(values, key=lambda a: abs(values[a]))
        if abs(values[axis]) < START_THRESHOLD:
            return None
        return axis, (0 if values[axis] > 0 else 1)

    def canStart(self):
        # nie wchodź w drogę jogowi myszką i poczekaj, aż Arduino skończy hamowanie
        return not self.cj.active and self.cj.pressed is None and time.time() >= self.ready_at

    # ---------- start / stop przez ContinuousJog ----------
    def startJog(self, want):
        self.current = want
        self.cj.pressed = want          # startContinuous() czyta oś i kierunek stąd
        self.cj.startContinuous()
        self.cj.pressed = None          # myszka dalej działa normalnie
        # jeśli start się nie udał (poza zasięgiem / brak połączenia), self.current zostaje –
        # nowa próba dopiero po puszczeniu gałki, więc okienka z błędem się nie mnożą

    def releaseJog(self):
        if self.current is None:
            return
        self.current = None
        if self.cj.active:
            self.cj.stop()
            self.ready_at = time.time() + self.cj.speed() / FIRMWARE_ACCEL + SETTLE_EXTRA_S