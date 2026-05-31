"""
Запуск веб-сервиса «Система мониторинга пересдач».

Этот скрипт гарантированно запускает сервер из правильной папки проекта,
чтобы статические файлы (CSS, изображения) подхватывались корректно.
Достаточно выполнить из корня проекта:

    python run.py

После запуска откройте в браузере http://127.0.0.1:8000
"""
import os
import sys

import uvicorn

if __name__ == "__main__":
    # Переходим в папку, где лежит этот файл, — корень проекта.
    project_root = os.path.dirname(os.path.abspath(__file__))
    os.chdir(project_root)
    sys.path.insert(0, project_root)

    print("Запуск сервиса из:", project_root)
    print("Откройте в браузере: http://127.0.0.1:8000")
    uvicorn.run("app.main:app", host="127.0.0.1", port=8000, reload=True)
