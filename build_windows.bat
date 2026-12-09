@echo off
setlocal

rem Build locale dell'eseguibile onedir. L'installer NSIS viene creato separatamente.
python -m pip install -r requirements.txt pyinstaller
python -m PyInstaller --noconfirm --clean --windowed ^
  --name "CollaudoSuite" ^
  --icon "collaudo_suite\assets\app_icon.ico" ^
  --collect-all matplotlib ^
  --collect-all nltk ^
  --collect-all onnxruntime ^
  --collect-all tokenizers ^
  --collect-all openvino ^
  --collect-all openvino_genai ^
  --collect-all openvino_tokenizers ^
  --collect-all huggingface_hub ^
  --collect-all hf_xet ^
  --hidden-import truststore ^
  --add-data "collaudo_suite\assets\Dizionario_tecnico.csv;collaudo_suite\assets" ^
  --add-data "collaudo_suite\assets\Dizionario_sinonimi_Breton.json;collaudo_suite\assets" ^
  --add-data "collaudo_suite\assets\ai_config.json;collaudo_suite\assets" ^
  --add-data "collaudo_suite\assets\Regole_classificazione.json;collaudo_suite\assets" ^
  --add-data "collaudo_suite\assets\GUIDA_SEMANTICA.md;collaudo_suite\assets" ^
  --add-data "collaudo_suite\assets\GUIDA_AI_IBRIDA.md;collaudo_suite\assets" ^
  --add-data "config\ai_config.json;config" ^
  --hidden-import PySide6.QtPrintSupport ^
  --hidden-import PySide6.QtPdf ^
  --hidden-import PySide6.QtPdfWidgets ^
  --hidden-import collaudo_suite.checklist.data ^
  --add-data "collaudo_suite\checklist\data;collaudo_suite\checklist\data" ^
  --add-data "collaudo_suite\assets\Guida_operativa_Collaudo_Suite.pdf;collaudo_suite\assets" ^
  --add-data "collaudo_suite\assets\app_icon.png;collaudo_suite\assets" ^
  --add-data "collaudo_suite\assets\spin_up.png;collaudo_suite\assets" ^
  --add-data "collaudo_suite\assets\spin_down.png;collaudo_suite\assets" ^
  --add-data "version.txt;." ^
  run_suite.py

if errorlevel 1 exit /b %errorlevel%
echo Build completata in dist\CollaudoSuite
endlocal
