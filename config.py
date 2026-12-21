import os
from dotenv import load_dotenv
from datetime import timedelta


load_dotenv()


class Config:
    BASE_DIR = os.path.abspath(os.path.dirname(__file__))
    PORT = int(os.environ.get('PORT', 5001))
    DEBUG = os.environ.get('DEBUG', 'false').lower() in ('1', 'true')
    # API 文件預設關閉，避免正式環境對外公開整份 API 規格；開發時設 ENABLE_SWAGGER=true
    ENABLE_SWAGGER = os.environ.get('ENABLE_SWAGGER', 'false').lower() in ('1', 'true')
    SECRET_KEY = os.environ.get('SECRET_KEY', 'mysecretkey')
    SQLALCHEMY_DATABASE_URI = os.environ.get(
        'SQLALCHEMY_DATABASE_URI', 'mysql+pymysql://admin:admin@localhost:3306/db')
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    # 沒設定就啟動失敗：寫死的預設值任何人都能拿來偽造 admin token
    JWT_SECRET_KEY = os.environ['JWT_SECRET_KEY']
    JWT_ACCESS_TOKEN_EXPIRES = timedelta(days=365)
    DST_MSSQL = os.environ.get(
        'DST_MSSQL', 'Driver={FreeTDS};Server=ip;port=4876;UID=sa;PWD=password;Database=db')
    MAX_CONTENT_LENGTH = 64 * 1024 * 1024  # 單一請求上限（含 base64 圖片）
    IMG_PATH = os.environ.get(
        'IMG_PATH', './img')  # Image.path 的前綴，檔案本身在 SeaweedFS
    # SeaweedFS 的 S3 API；預設值對應 docker-compose.yml 的本機開發環境
    S3_ENDPOINT_URL = os.environ.get('S3_ENDPOINT_URL', 'http://localhost:8333')
    S3_BUCKET = os.environ.get('S3_BUCKET', 'dst')
    S3_ACCESS_KEY = os.environ.get('S3_ACCESS_KEY', 'admin')
    S3_SECRET_KEY = os.environ.get('S3_SECRET_KEY', 'admin')
