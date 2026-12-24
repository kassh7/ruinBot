FROM python:3.12

# A printek és a logging azonnal kijön a container logba, ne 8KB bufferben várjon.
ENV PYTHONUNBUFFERED=1

RUN apt -y update && apt -y upgrade && apt -y install --no-install-recommends fonts-noto-color-emoji
ADD ./requirements.txt /app/requirements.txt
WORKDIR /app
RUN pip install -r requirements.txt
ADD . /app

CMD [ "python", "main.py" ]