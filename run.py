from dotenv import load_dotenv
import os
import secrets
load_dotenv()
if not os.environ.get('SECRET_KEY'):
    os.environ['SECRET_KEY']=secrets.token_hex(32)
from app import create_app
app=create_app()
if __name__ == '__main__':
    app.run(debug=False,host='127.0.0.1',port=5000)
