- The Pi hardware libraries (picamera2, pigpio) do not exist off the Pi. The top of
  test_cat_finder.py replaces them with MagicMock in sys.modules before importing
  cat_finder. Never import them for real; use the names cat_finder already imported.
- Never touch AWS. Pass MagicMock objects as DynamoDB tables and the S3 client. For
  failures, use the real botocore classes, for example
  `ClientError({"Error": {"Code": "500", "Message": "x"}}, "PutItem")` or
  `EndpointConnectionError(endpoint_url="https://x")`.
- process_detection saves images under imgs/. Patch `cat_finder.os.makedirs`,
  `cat_finder.os.remove` and `cat_finder.os.path.exists` as TestProcessDetection does.
  Its setUp provides request, imx500, intrinsics, the tables, the S3 client and labels.
- To control timestamps or file names, patch `cat_finder.datetime` and `cat_finder.uuid`.
- main() loops forever and talks to hardware. Prefer testing the helper it calls. If
  main() itself must run, patch `cat_finder.time.sleep` to raise KeyboardInterrupt so
  one iteration runs. Mock the camera, model, GPIO, AWS, settings and output streams.
  When run_cycle is available, call it directly to exercise a single capture.
