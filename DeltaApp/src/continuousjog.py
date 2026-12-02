""" Płynny JOG w aplikacji Delta.

Krótkie kliknięcie przycisku X+/X-/... działa jak dotąd (jeden krok o "Jog step").
Przytrzymanie dłużej niż HOLD_DELAY_MS uruchamia ruch ciągły:
  * online  – wysyła do Arduino komendę <J{...}> (tryb z pliku jog.ino), potem keepalive
              co KEEPALIVE_S, a po puszczeniu przycisku <J{"d":0}>,
  * offline – płynnie przesuwa model 3D.
Prędkość joga bierze się z pola "Velocity": 100% = JOG_MAX_SPEED mm/s.
"""
import json
import time
from tkinter import messagebox

from collisionException import CollisionException

HOLD_DELAY_MS = 250        # po jakim czasie przytrzymania zaczyna się ruch ciągły
KEEPALIVE_S = 0.1          # co ile wysyłać "nadal trzymam" (Arduino ma watchdog 400 ms)
JOG_MAX_SPEED = 100.0      # [mm/s] przy Velocity = 100%
JOG_MAX_TRAVEL = 400.0     # [mm] maks. droga sprawdzana w jednym ruchu
JOG_CHECK_STEP = 2.0       # [mm] gęstość sprawdzania zasięgu/kolizji
JOG_SAFETY_MARGIN = 2.0    # [mm] zapas przed granicą
OFFLINE_TICK_MS = 50       # odświeżanie symulacji offline

AXES = {"x": 0, "y": 1, "z": 2}


class ContinuousJog:

    def __init__(self, gui):
        self.gui = gui
        self.hold_timer = None
        self.pressed = None            # (axis, direction) wciśniętego przycisku
        self.active = False            # trwa ruch ciągły
        self.sign = 1
        self.send_start = False
        self.send_stop = False
        self.start_msg = None
        self.last_keepalive = 0.0
        self.offline_job = None

        buttons = [(gui.x_plus_button, "x", 0), (gui.x_minus_button, "x", 1),
                   (gui.y_plus_button, "y", 0), (gui.y_minus_button, "y", 1),
                   (gui.z_plus_button, "z", 0), (gui.z_minus_button, "z", 1)]
        # bind() zastępuje dotychczasowe '<ButtonPress-1>' ustawione w jogFrame
        for button, axis, direction in buttons:
            button.bind('<ButtonPress-1>', lambda e, a=axis, d=direction: self.press(a, d))
            button.bind('<ButtonRelease-1>', lambda e, a=axis, d=direction: self.release(a, d))

    # ---------- przyciski ----------
    def press(self, axis, direction):
        if self.pressed or self.active:
            return
        self.pressed = (axis, direction)
        self.hold_timer = self.gui.root.after(HOLD_DELAY_MS, self.startContinuous)

    def release(self, axis, direction):
        if self.pressed is None:
            return
        self.pressed = None
        if self.hold_timer is not None:
            # krótkie kliknięcie -> stary jog o jeden krok
            self.gui.root.after_cancel(self.hold_timer)
            self.hold_timer = None
            self.gui.Jog(None, axis=axis, direction=direction)
        else:
            self.stop()

    # ---------- ruch ciągły ----------
    def startContinuous(self):
        self.hold_timer = None
        if self.pressed is None:
            return
        axis, direction = self.pressed
        index = AXES[axis]
        self.sign = 1 if direction == 0 else -1

        travel = self.maxTravel(index, self.sign) - JOG_SAFETY_MARGIN
        if travel <= 0:
            self.gui.coord_warning_label.grid(row=8, column=3, rowspan=1)   # "Coordinates out of range!"
            return
        speed = self.speed()

        if self.gui.online.get():
            if not self.gui.serial_connected:
                messagebox.showinfo(title="Not connected", message="Connect to device before jogging.")
                return
            message = {"a": index, "d": self.sign, "v": round(speed, 1), "m": round(travel, 1),
                       "c": [round(coord, 2) for coord in self.gui.position]}
            self.start_msg = '<J' + json.dumps(message).replace(" ", "") + '>'
            self.active = True
            self.send_stop = False
            self.send_start = True          # wyśle się w sendData(), jak każda inna komenda
        else:
            self.active = True
            self.offline_index = index
            self.offline_start = [p + t for p, t in zip(self.gui.position, self.gui.delta.TCP)]
            self.offline_travel = 0.0
            self.offline_max = travel
            self.offline_step = speed * OFFLINE_TICK_MS / 1000
            self.offlineTick()

    def stop(self):
        if not self.active:
            return
        self.active = False
        if self.offline_job is not None:
            self.gui.root.after_cancel(self.offline_job)
            self.offline_job = None
            return
        if self.send_start:                 # start jeszcze nie poszedł – nic nie wysyłaj
            self.send_start = False
            return
        self.send_stop = True

    def speed(self):
        try:
            percent = int(str(self.gui.velocity_combobox.get()).strip('%'))
        except ValueError:
            percent = 10
        return JOG_MAX_SPEED * percent / 100

    def maxTravel(self, index, sign):
        """ Ile mm można przejechać wzdłuż osi bez wyjścia z zasięgu i bez kolizji (ten sam model co w aplikacji). """
        delta = self.gui.delta
        start = [p + t for p, t in zip(self.gui.position, delta.TCP)]
        travel = 0.0
        while travel + JOG_CHECK_STEP <= JOG_MAX_TRAVEL:
            point = list(start)
            point[index] += sign * (travel + JOG_CHECK_STEP)
            try:
                delta.calculateIPK(point)
            except (TypeError, ValueError, ZeroDivisionError, CollisionException):
                break
            travel += JOG_CHECK_STEP
        try:                                # przywróć stan modelu dla aktualnej pozycji
            delta.calculateIPK(start)
        except (TypeError, ValueError, ZeroDivisionError, CollisionException):
            pass
        return travel

    # ---------- wysyłanie (wywoływane z DeltaGUI.sendData) ----------
    def sendData(self):
        gui = self.gui
        if not gui.serial_connected:
            return
        now = time.time()
        if self.send_start:
            gui.ser.write(self.start_msg.encode('utf-8'))
            print(f"{self.start_msg = }")
            self.send_start = False
            self.last_keepalive = now
        elif self.send_stop:
            gui.ser.write('<J{"d":0}>'.encode('utf-8'))
            self.send_stop = False
        elif self.active and now - self.last_keepalive >= KEEPALIVE_S:
            gui.ser.write(('<J{"d":%d}>' % self.sign).encode('utf-8'))
            self.last_keepalive = now

    # ---------- symulacja offline ----------
    def offlineTick(self):
        self.offline_job = None
        if not self.active:
            return
        self.offline_travel = min(self.offline_travel + self.offline_step, self.offline_max)
        point = list(self.offline_start)
        point[self.offline_index] += self.sign * self.offline_travel
        self.gui.jog = 0
        self.gui.update3DPlot(manual=False, xyz=point)
        if self.offline_travel >= self.offline_max:
            self.active = False
            return
        self.offline_job = self.gui.root.after(OFFLINE_TICK_MS, self.offlineTick)