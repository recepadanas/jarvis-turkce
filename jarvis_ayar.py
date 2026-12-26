"""Bu surumun ayarlari: Turkce, "Jarvis" ile uyanma, hologram, otomatik baslatma.

  py -3.12 jarvis_ayar.py                    paketleri kurar, ayarlari yapar
  py -3.12 jarvis_ayar.py --otomatik-kapat   Windows ile baslamayi kapatir"""
import subprocess
import sys
from pathlib import Path

RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
UYANMA = ["faster-whisper"]          # "Jarvis" diye uyanma ve soz kesme
MESAJ = ["winrt-runtime", "winrt-Windows.Foundation", "winrt-Windows.Foundation.Collections",
         "winrt-Windows.Storage.Streams", "winrt-Windows.ApplicationModel",
         "winrt-Windows.UI.Notifications", "winrt-Windows.UI.Notifications.Management"]


def autostart(on: bool) -> None:
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN, 0, winreg.KEY_ALL_ACCESS) as key:
        if on:
            exe = Path(sys.executable).with_name("pythonw.exe")
            exe = exe if exe.exists() else Path(sys.executable)
            script = Path(__file__).resolve().with_name("main.py")
            winreg.SetValueEx(key, "JARVIS_AI", 0, winreg.REG_SZ, f'"{exe}" "{script}"')
        else:
            try:
                winreg.DeleteValue(key, "JARVIS_AI")
            except FileNotFoundError:
                pass


def kur(baslik: str, paketler: list) -> None:
    print(f"{baslik} kuruluyor...")
    if subprocess.run([sys.executable, "-m", "pip", "install", "-q", *paketler]).returncode:
        print(f"UYARI - {baslik} kurulamadi; diger her sey calisir.")


def main() -> None:
    if "--otomatik-kapat" in sys.argv:
        autostart(False)
        print("TAMAM - Jarvis artik Windows ile baslamayacak.")
        return
    ad = input("Jarvis sana nasil hitap etsin? Adin: ").strip()
    from memory.config_manager import update_config
    ayar = dict(user_language="Turkish", hologram=True, wake_word_enabled=True, morning_brief_enabled=True)
    if ad:
        ayar["user_name"] = ad
    update_config(**ayar)
    kur("Uyanma ve soz kesme paketi", UYANMA)
    if sys.platform == "win32":
        kur("Mesaj okuma paketleri", MESAJ)
        if input("Windows acilinca otomatik baslasin mi? (e/h): ").strip().lower().startswith("e"):
            autostart(True)
            print("Otomatik baslatma acildi.")
    print("TAMAM - Jarvis ayarlandi. Baslatmak icin: py -3.12 main.py")


if __name__ == "__main__":
    main()
