import cv2
import numpy as np

# ---------- SETTINGS ----------
MARKER_SIZE = 0.055      # real black-square width in meters (0.12 for printed ones)
FOCAL_PX = 529           # MUST recalibrate on the Pi camera (see below)
RES = (640, 480)         # keep fixed after calibrating
HEADLESS = False         # True over plain SSH (prints text, no window)
NAMES = {0: "Kitchen", 1: "Table 1", 2: "Table 2", 3: "Table 3"}
# ------------------------------

# Camera: Pi camera if available, else webcam (for testing on laptop)
try:
    from picamera2 import Picamera2
    picam = Picamera2()
    picam.configure(picam.create_preview_configuration(
        main={"size": RES, "format": "RGB888"}))
    picam.start()
    def get_frame():
        return picam.capture_array()
except ImportError:
    cap = cv2.VideoCapture(0)
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, RES[0])
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, RES[1])
    def get_frame():
        ok, f = cap.read()
        return f if ok else None

# ArUco (works on old and new OpenCV)
if hasattr(cv2.aruco, "ArucoDetector"):
    _dict = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
    _det = cv2.aruco.ArucoDetector(_dict, cv2.aruco.DetectorParameters())
    detect = lambda img: _det.detectMarkers(img)[:2]
else:
    _dict = cv2.aruco.Dictionary_get(cv2.aruco.DICT_4X4_50)
    _params = cv2.aruco.DetectorParameters_create()
    detect = lambda img: cv2.aruco.detectMarkers(img, _dict, parameters=_params)[:2]

def find_markers(frame):
    """Returns list of dicts: id, offset (-1..+1), distance (m), width (px)."""
    corners, ids = detect(frame)
    found = []
    if ids is None:
        return found, corners, ids
    half = frame.shape[1] / 2
    for c, i in zip(corners, ids.flatten()):
        pts = c[0]
        offset = (pts[:, 0].mean() - half) / half
        width = np.mean([np.linalg.norm(pts[k] - pts[(k + 1) % 4]) for k in range(4)])
        distance = MARKER_SIZE * FOCAL_PX / width
        found.append({"id": int(i), "offset": offset,
                      "distance": distance, "width": width})
    found.sort(key=lambda m: m["distance"])   # nearest first
    return found, corners, ids

while True:
    frame = get_frame()
    if frame is None:
        break

    markers, corners, ids = find_markers(frame)

    if HEADLESS:
        if markers:
            print(" | ".join(
                f"{NAMES.get(m['id'], m['id'])}: {m['distance']:.2f}m, off {m['offset']:+.2f}"
                for m in markers))
        else:
            print("no markers")
        if cv2.waitKey(100) == ord("q"):
            break
        continue

    if ids is not None:
        cv2.aruco.drawDetectedMarkers(frame, corners, ids)
    for n, m in enumerate(markers):
        txt = f"{NAMES.get(m['id'], 'ID ' + str(m['id']))}: {m['distance']:.2f} m  off {m['offset']:+.2f}"
        cv2.putText(frame, txt, (10, 25 + n * 25),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 0), 2)
    if not markers:
        cv2.putText(frame, "no markers", (10, 25),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 255), 2)

    cv2.imshow("vision", frame)
    if cv2.waitKey(1) & 0xFF == ord("q"):
        break

cv2.destroyAllWindows()
