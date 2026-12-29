"""Launch the local course report reviewer."""
import argparse

import uvicorn

from .agent import configure_provider


def main():
    parser = argparse.ArgumentParser(description='课程设计报告格式审查与修复系统')
    parser.add_argument('--port', type=int, default=8765)
    args = configure_provider(parser, web=True)
    uvicorn.run('course_review.web:app', host='127.0.0.1', port=args.port)


if __name__ == '__main__':
    main()
