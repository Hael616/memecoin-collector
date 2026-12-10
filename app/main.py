import asyncio

from app.sources.pumpfun import monitor_wallet


async def main():
    await monitor_wallet()

if __name__ == "__main__":
    asyncio.run(main())