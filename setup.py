from setuptools import setup, find_packages

setup(
    name="plsql_migrator",
    version="1.0.0",
    description="Production-grade PL/SQL (Oracle) → T-SQL (SQL Server) migration tool",
    packages=find_packages(),
    python_requires=">=3.11",
    install_requires=open("requirements.txt").read().splitlines(),
    entry_points={
        "console_scripts": [
            "plsql-migrate=cli:main",
        ]
    },
)
