from waitress import serve
from app import app

if __name__ == '__main__':
    serve(app, host='127.0.0.1', port=5000, threads=4, max_request_body_size=100 * 1024 * 1024)
