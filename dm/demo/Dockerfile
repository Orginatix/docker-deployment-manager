FROM python:3.12-alpine
ARG VERSION=1
ARG BROKEN=0
ENV VERSION=$VERSION BROKEN=$BROKEN
COPY server.py .
CMD ["python","server.py"]
