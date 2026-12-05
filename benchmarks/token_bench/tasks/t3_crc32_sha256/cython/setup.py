from setuptools import Extension, setup
from Cython.Build import cythonize

ext = Extension(
    "kernel_cy",
    ["kernel.pyx"],
    extra_compile_args=["-O3"],
    libraries=["m"],
)

setup(
    name="kernel_cy",
    ext_modules=cythonize([ext], language_level=3),
)
