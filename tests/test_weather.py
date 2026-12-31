"""Rain/snow forecast parsing (nfai.slate.weather_at) with a fake Open-Meteo answer."""
import sys, datetime as dt
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from nfai import slate

ko = dt.datetime(2027, 1, 3, 18, 0, tzinfo=dt.timezone.utc)
def fake(prec, snow, wind=12.0):
    times = [(ko + dt.timedelta(hours=h - 2)).strftime("%Y-%m-%dT%H:%M") for h in range(8)]
    class R:
        def json(self):
            return {"hourly": {"time": times, "wind_speed_10m": [wind] * 8, "precipitation": prec, "snowfall": snow}}
    return lambda *a, **k: R()
cases = [([0] * 8, [0] * 8, False), ([0, 0, 0.4, 0.3, 0.2, 0.2, 0, 0], [0] * 8, True),
         ([3, 3, 0, 0.1, 0, 0, 0, 0], [0] * 8, False),            # rain before kickoff only
         ([0] * 8, [0, 0, 0, 0, 0.2, 0, 0, 0], True)]             # snow during the game
for prec, snow, want in cases:
    slate.requests.get = fake(prec, snow)
    wind, wet = slate.weather_at("BUF", ko)
    assert wind == 12.0 and wet is want, (prec, snow, wet)
def boom(*a, **k): raise OSError("down")
slate.requests.get = boom
assert slate.weather_at("BUF", ko) == (0.0, False)
print("weather tests passed")
