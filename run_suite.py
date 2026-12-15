import multiprocessing

from collaudo_suite.main import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
