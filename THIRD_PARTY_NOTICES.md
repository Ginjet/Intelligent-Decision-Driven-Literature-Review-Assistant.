# Third-Party Notices

The repository's MIT License covers code and documentation owned by this
project. It does not replace, extend, or override the licenses of third-party
packages, models, services, or other materials used with the project.

The dependency metadata in `pyproject.toml` and `uv.lock` is the authoritative
inventory for a particular revision. Important license terms include:

## PyMuPDF

PyMuPDF is offered upstream under GNU AGPL and commercial licensing options.
See the upstream
[license and copyright information](https://pymupdf.readthedocs.io/en/latest/about.html#license-and-copyright)
for the applicable terms and licensing contacts.

## MinerU

MinerU is a required installation dependency of this project. Its upstream
license is based on the Apache License 2.0 and includes additional terms. Read
the official
[MinerU license](https://github.com/opendatalab/MinerU/blob/master/LICENSE.md)
before using or redistributing it.

## LangGraph

The local Agent uses LangGraph for its synchronous turn graph. LangGraph and
its direct runtime packages are distributed under the MIT License. Consult
the package metadata for the exact version resolved in `uv.lock`.

## Streamlit

The local Agent uses Streamlit for its local UI. Streamlit is distributed under
the Apache License 2.0. Consult the package metadata for the exact version
resolved in `uv.lock`.

## Your responsibilities

Third-party licenses may impose obligations based on distribution, commercial
use, network services, modifications, or other deployment details. Downstream
users and distributors must independently review the versions they use and
determine which license terms apply to their own use case. This notice is
informational and is not legal advice.
