# MemriBoard

## Memristors are coming!

This program is designed to conduct experiments on memristors and memristrive crossbar arrays using various measurement architectures (for example, MemArdBoard and MemRaspBoard boards). The program includes the functionality of taking measurements and taking various characteristics of memristors, automatic testing, using memristors as ReRAM memory, performing mathematical operations and working with artificial neural networks. The program also has a memristor simulator, so you can try it without the hardware.

![Program view](docs/assets/general.png)

## Installation

To run MemriBoard, you need a Python interpreter with a version of at least 3.9.6. To clone the repository, run the command:

```bash
git clone git@github.com:neurocomputer/MemBoard.git
```

Next, configure the virtual environment and install the necessary packages:

```bash
python3 -m venv venv
. venv/bin/activate
python3 -m pip install --upgrade pip
pip install -r requirements.txt
```

### First launch

Use the file 'main.py' to start the program. After starting the program, the files `settings.ini` (contains the necessary settings), `base.db` (database of experimental results), `app.log` (program log) will be automatically created in the directory. When you are using the app in simulation mode, files with the extension `.cb` containing the memristor array model will also be created.

## User manual

User manuals are available in the [`/docs` folder](https://github.com/neurocomputer/MemBoard/blob/main/docs/README.md) in this repository.

## Pre-built binaries for Windows

For windows users there are pre-built binaries available. Dowload the archive below and unpack it. There are two folders inside (`gui`, `tickets`) and `main.exe` file. Run it to start the application. When updating the app, you only need to change `main.exe` file. In this case, all configuration and experiment data will remain in new version.

|Date|Link|Commentary|
|-|-|-|
|2025.02.16|[Download .zip](https://disk.yandex.ru/d/mRvaQKJZvJ8cKg)||
|2025.02.18|[Download .zip](https://disk.yandex.ru/d/sDn3gHRMWB_Ngw)|Testing updated|
|2025.02.28|[Download .zip](https://disk.yandex.ru/d/0tTmugFL6xE7eQ)|Many bugfixes|
|2025.03.10|[Download .zip](https://disk.yandex.ru/d/xJ0hcCIJJtwVqg)|Testing updated|

## Connecting through a remote server

In remote mode, the **client** sends commands through the server. The **worker** executes them on a connected board or in the simulator and returns the results. To test on one computer, run two instances of MemriBoard, one as the client and one as the worker.

1. **Start the server** by running `python server.py` from the project root. By default, the server listens on port `12345`.
2. **Connect the client.** Run `python main.py`. Select or create a crossbar, set **Board** to `remote`, and enter the server address. Click **↻** to check that the server is reachable. Then click **Connect** and enter a session key. A new key creates a session, and an existing key opens it.
3. **Connect the worker.** Run `python main.py` on the computer with the connected board or simulator. To use a physical board, select its type and connect to it. To use the simulator, set **Crossbar type** to `simulator` and **Board** to `offline`, then click **Connect**. In the main window, open **Settings → HTTP**, enter the address of the same server and the same session key, and click **Войти по ключу** (Join with key). The log displays `Поток запущен.` (Worker started).
4. **Verify the exchange.** On the client, press **Ctrl+U** and confirm the read. For a quick simulator test, use crossbars with **BL = 1** and **WL = 1** in both instances. The client displays the measured resistance, and the worker log shows `Результат отправлен.` (Result sent).

If the application and server run on the same computer, use `http://127.0.0.1:12345`. When connecting from another computer, replace `127.0.0.1` with the server’s address.

## Feedback

If you found a bug or have any questions or suggestions, please email `seach@inbox.ru` or create an [issue on GitHub](https://github.com/neurocomputer/MemriBoard/issues).
