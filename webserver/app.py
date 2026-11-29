from flask import Flask, send_from_directory, request, jsonify
from flask_cors import CORS
from uuid import UUID, uuid4
import os
import sqlite3
import threading

import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from manager.service.converters import convert_dac_to_volt, convert_adc_to_current
from manager import Manager
from manager.remote import DEFAULT_ADDRESS, RemoteConnect, RemoteOperationError

app = Flask(__name__)
CORS(app)

script_dir = os.path.dirname(os.path.abspath(__file__))
server_address = os.environ.get("MEMRIBOARD_ADDRESS", DEFAULT_ADDRESS)
MAX_MEASUREMENTS = 8
RESULT_BATCH_SIZE = 100
measurement_lock = threading.Lock()
measurement_db_path = os.environ.get(
    "MEMRIBOARD_MEASUREMENTS_DB", os.path.join(script_dir, ".memriboard-measurements.sqlite3")
)
measurement_db = None


def get_measurement_db():
    global measurement_db
    if measurement_db is not None:
        return measurement_db
    connection = sqlite3.connect(measurement_db_path, check_same_thread=False)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript("""
            CREATE TABLE IF NOT EXISTS measurements (
                id TEXT PRIMARY KEY,
                is_processing INTEGER NOT NULL DEFAULT 1,
                error TEXT,
                point_count INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS measurement_points (
                measurement_id TEXT NOT NULL REFERENCES measurements(id) ON DELETE CASCADE,
                sequence INTEGER NOT NULL,
                voltage REAL NOT NULL,
                current REAL NOT NULL,
                PRIMARY KEY (measurement_id, sequence)
            );
        """)
        with connection:
            connection.execute(
                "UPDATE measurements SET is_processing = 0, error = ? WHERE is_processing = 1",
                ("Серия прервана перезапуском сервера. Доступны сохранённые точки.",),
            )
    except sqlite3.Error:
        connection.close()
        raise
    measurement_db = connection
    return connection


man = Manager()

@app.route('/')
def index():
    return send_from_directory(script_dir, 'index.html')

@app.route('/style.css')
def css():
    return send_from_directory(script_dir, 'style.css')

@app.route('/logo.svg')
def logo():
    return send_from_directory(script_dir, 'logo.svg')

@app.route('/start_measurement', methods=['POST'])
def start_measurement():
    body = request.get_json(silent=True)
    measurement_id = body.get("measurement_id") if isinstance(body, dict) else None
    try:
        measurement_id = uuid4().hex if measurement_id is None else UUID(measurement_id).hex
    except (ValueError, TypeError, AttributeError):
        return jsonify(status="error", error="Некорректный идентификатор измерения."), 400

    with measurement_lock:
        db = get_measurement_db()
        if db.execute("SELECT 1 FROM measurements WHERE id = ?", (measurement_id,)).fetchone():
            return jsonify(status="ok", measurement_id=measurement_id)
        if db.execute("SELECT 1 FROM measurements WHERE is_processing = 1 LIMIT 1").fetchone():
            return jsonify(status="busy", error="Измерение уже выполняется."), 409
        with db:
            db.execute("INSERT INTO measurements (id) VALUES (?)", (measurement_id,))
            db.execute(
                "DELETE FROM measurements WHERE rowid IN "
                "(SELECT rowid FROM measurements ORDER BY rowid DESC LIMIT -1 OFFSET ?)",
                (MAX_MEASUREMENTS,),
            )
        try:
            threading.Thread(target=process_measurement, args=(measurement_id,), daemon=True).start()
        except RuntimeError:
            finish_measurement(measurement_id, "Не удалось запустить измерение.")
            app.logger.exception("Could not start measurement thread")
    return jsonify(status="ok", measurement_id=measurement_id)


def finish_measurement(measurement_id, error):
    db = get_measurement_db()
    with db:
        db.execute(
            "UPDATE measurements SET is_processing = 0, error = ? WHERE id = ?",
            (error, measurement_id),
        )


def save_point(measurement_id, voltage, current):
    db = get_measurement_db()
    with db:
        db.execute(
            "INSERT INTO measurement_points (measurement_id, sequence, voltage, current) "
            "SELECT id, point_count, ?, ? FROM measurements WHERE id = ?",
            (voltage, current, measurement_id),
        )
        db.execute("UPDATE measurements SET point_count = point_count + 1 WHERE id = ?", (measurement_id,))


def process_measurement(measurement_id):
    error_message = None
    try:
        interface = RemoteConnect(timeout=2)
        key = os.environ.get("MEMRIBOARD_SESSION_KEY")
        if not key or not interface.connect(server_address, key):
            error_message = "Не удалось подключиться к сессии платы."
            return
        file_path = os.path.join(script_dir, 'iv-curve.txt')
        with open(file_path, 'r') as file:
            for line in file:
                line = line.strip()
                if not line:
                    continue

                v = line.split(',')
                task_data = {
                    'mode_flag': int(v[0]) if v[0] else 7,
                    'vol': int(v[1]) if len(v) > 1 else 0,
                    't_ms': int(v[2]) if len(v) > 2 else 0,
                    't_us': int(v[3]) if len(v) > 3 else 0,
                    'sign': int(v[4]) if len(v) > 4 else 0,
                    'id': int(v[5]) if len(v) > 5 else 0,
                    'wl': int(v[6]) if len(v) > 6 else 0,
                    'bl': int(v[7]) if len(v) > 7 else 0
                }
                result = interface.execute_checked(task_data)
                point = {
                    'voltage': convert_dac_to_volt(dac_bit=man.dac_bit, vol_ref_dac=man.vol_ref_dac, dac_value=task_data['vol'], sign=task_data['sign']),
                    'current': convert_adc_to_current(man.dac_bit,
                                                        man.vol_ref_dac,
                                                        man.gain,
                                                        man.res_load,
                                                        man.vol_read,
                                                        man.adc_bit,
                                                        man.vol_ref_adc,
                                                        man.res_switches,
                                                        int(result[0]),
                                                        task_data['vol'],
                                                        task_data['sign'])
                }
                with measurement_lock:
                    save_point(measurement_id, point['voltage'], point['current'])
    except RemoteOperationError as error:
        error_message = error.description
        app.logger.error("%s", error)
    except Exception:
        error_message = "Измерение прервано из-за ошибки сервера."
        app.logger.exception("Measurement failed")
    finally:
        with measurement_lock:
            finish_measurement(measurement_id, error_message)


def get_measurement(db):
    measurement_id = request.args.get("measurement_id")
    if measurement_id is None:
        return db.execute("SELECT * FROM measurements ORDER BY rowid DESC LIMIT 1").fetchone()
    return db.execute("SELECT * FROM measurements WHERE id = ?", (measurement_id,)).fetchone()


@app.route('/get_result', methods=['GET'])
def get_result():
    try:
        cursor = int(request.args.get("cursor", "0"))
        if cursor < 0:
            raise ValueError
    except ValueError:
        return jsonify(error="Некорректный номер точки."), 400
    with measurement_lock:
        db = get_measurement_db()
        measurement = get_measurement(db)
        if measurement is None:
            return jsonify(error="Измерение больше недоступно."), 404
        total = measurement["point_count"]
        if cursor > total:
            return jsonify(error="Номер точки выходит за границы измерения."), 400
        points = [
            dict(point) for point in db.execute(
                "SELECT voltage, current FROM measurement_points WHERE measurement_id = ? "
                "AND sequence >= ? ORDER BY sequence LIMIT ?",
                (measurement["id"], cursor, RESULT_BATCH_SIZE),
            )
        ]
        next_cursor = cursor + len(points)
        response = jsonify(
            points=points,
            next_cursor=next_cursor,
            has_more=next_cursor < total,
            is_processing=bool(measurement["is_processing"]),
            error=measurement["error"],
        )
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route('/check_status', methods=['GET'])
def check_status():
    with measurement_lock:
        db = get_measurement_db()
        measurement = get_measurement(db)
        if measurement is None:
            return jsonify(is_processing=False, error=None)
        return jsonify(is_processing=bool(measurement["is_processing"]), error=measurement["error"])


if __name__ == '__main__':
    app.run(host='127.0.0.1', port=5000)