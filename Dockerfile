FROM apify/actor-python:3.13

COPY --chown=myuser:myuser requirements.txt ./

RUN echo "Python version:" \
 && python --version \
 && pip install --no-cache-dir -r requirements.txt

COPY --chown=myuser:myuser . ./

RUN python -m compileall -q careers_jobs/

CMD ["python", "-m", "careers_jobs"]
