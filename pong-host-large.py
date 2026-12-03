import argparse
import os
import runpy
import sys

import pyglet
from pyglet import gl
from pyglet.math import Mat4

HERE = os.path.dirname(os.path.abspath(__file__))
HOST = os.path.join(HERE, "pong-audio-host-do-not-edit.py")

parser = argparse.ArgumentParser(description="Run the unmodified host in a larger window")
parser.add_argument("--scale", type=float, help="window size as a multiple of 800x450 (default: fits ~85%% of the screen)")
parser.add_argument("--fullscreen", action="store_true")
ours, rest = parser.parse_known_args()
sys.argv = [HOST] + rest

Base = pyglet.window.Window


class LargeWindow(Base):

    def __init__(self, *args, width=800, height=450, **kwargs):
        self._logical = (width, height)
        if ours.fullscreen:
            kwargs["fullscreen"] = True
        else:
            screen = pyglet.display.get_display().get_default_screen()
            scale = ours.scale or min(screen.width * 0.85 / width, screen.height * 0.85 / height)
            kwargs.update(width=int(width * scale), height=int(height * scale), resizable=True)
        super().__init__(*args, **kwargs)

    @property
    def width(self):
        return self._logical[0]

    @width.setter
    def width(self, value):
        pass

    @property
    def height(self):
        return self._logical[1]

    @height.setter
    def height(self, value):
        pass

    def _fit(self):
        fw, fh = self.get_framebuffer_size()
        lw, lh = self._logical
        s = min(fw / lw, fh / lh)
        vw, vh = int(lw * s), int(lh * s)
        gl.glViewport((fw - vw) // 2, (fh - vh) // 2, vw, vh)
        self.projection = Mat4.orthogonal_projection(0, lw, 0, lh, -8192, 8192)

    def _on_internal_resize(self, width, height):
        self._fit()
        self.dispatch_event("on_resize", *self._logical)

    def _on_internal_scale(self, scale, dpi):
        self._fit()
        self.dispatch_event("on_scale", scale, dpi)


pyglet.window.Window = LargeWindow
runpy.run_path(HOST, run_name="__main__")
