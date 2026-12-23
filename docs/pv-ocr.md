## PV OCR

This document describes how test PVs are generated, how the table of contents of a PV is determined, and how to set
up DVC and get the data.

### Generating test PVs

The OCR test set in [ml/data/testdata](../ml/data/README.md) pairs PV scans with the 510b EMLs
they should match. Handwritten models we have no scans of are made by generating the form from
the template and EML, then filling it in by hand and scanning it.

- **Models.** Download the templates from kiesraad.nl. [pv-models.md](pv-models.md) lists which models hold handwritten vote counts.
- **Corrections.** The `uitslagenportaal-test-emls` repo has branches `auto-<election>-tel`.
  There, each `correctie_*.zip` follows the `definitieve-documenten_*.zip` it corrects, in
  commit order; the inner `Telling_*.zip` holds the 510b. Name the copies as the test set's
  [layout](../ml/data/README.md#layout) says.
- **Generating.** Overlay the template PDF with PyMuPDF rather than filling its ODT, which
  is built from absolutely positioned frames. Redact the blue `<…>` placeholders but keep
  their graphics, then draw text at their positions. Print what OSV would print and leave the
  handwritten fields empty; on a corrigendum (Na 14-2) that means names and Oorspronkelijk
  values printed and the Gecorrigeerd boxes empty. Write a txt per PV listing, per page, each
  number to write in. Print a PV complete, with every list, as real ones are. Put a
  "Geen officiële PV" watermark on page 1.
- **Layout.** Compare the result with real PVs of the model, page by page. A real Na 14-2
  Bijlage 1 gives "Is er een gecorrigeerde uitslag?" and the B1-2.4 heading a page of their
  own, prints I and J also when 0, and names the columns used in "Totaal lijst (kolom 1 + 2)".
  Removing the openbaar-lichaam variants of the template text needs the paragraph wrapped
  again.
- **Naming.** Name a generated PV as the PV classifier would, and check it with
  `classify_pvs`.
- **EML fields.** In a stembureau's `ReportingUnitVotes`, `Cast` holds the opgeroepenen, not
  H. E is `TotalCounted` and H is E + blanco + ongeldig. A–D are the `UncountedVotes`
  for geldige stempassen, volmachtbewijzen and kiezerspassen, and for toegelaten kiezers; I
  and J are the `UncountedVotes` for meer and minder getelde stembiljetten. List numbers within
  a kieskring can skip numbers. Candidate names come from the kieskring's 230b.
- **PyMuPDF.** Insert text under a font name that is not already used in the document, or
  pages built with `show_pdf_page` render garbled.
- **Checking.** Compare every printed value in the generated PDF's text layer with the EML
  before printing.

### Table of contents

`PvDetermineTOC` (`pv_ocr/utils/pv_toc.py`) determines what each page of a PV holds from the
headings alone. Only the top fifth (20%) of each page is rendered and read with Tesseract, and the
heading titles are matched fuzzily, since OCR misreads them heavily. A "Lijst N" heading gives a
candidate votes page its list number. A "Vervolg lijst N" heading, or a following page without a
heading, is a continued page (`candidate-votes-continued`) of that list. Such a continued page, or
any page left unknown, whose body (15-85% of the height) holds no ink is an empty page instead; an
unknown page with ink is read again down to 40%, as a block above its heading can push the heading
out of the top fifth, and, if still unknown, turned upright when Tesseract finds it scanned sideways
or upside down. A list number that OCR
misread or could not read is inferred from the neighbouring lists, only when exactly one number fits
between them, or from the number a continued page names; the command marks such a number with a "?".

`determine_pv_toc` runs it on files and prints a table of contents per file; nothing is written to
the database. `--crop-fraction` sets the share of the page read, `--json` prints the table as JSON
and `--show-text` the text of pages not recognized.

With a model, only the contents that model has are recognized (`MODEL_CONTENTS`). The command
takes the model from the `/PvModel` metadata the classifier writes, so the limits apply to classified
copies; a file without a known `/PvModel` is skipped. `--model` sets the model for every file without
reading the metadata, and `--no-model` reads every file unrestricted.

```bash
docker compose run --rm backend-scripts python manage.py determine_pv_toc <path> --limit 3
```

### Machine learning

#### Preparation

DVC, MLflow and the other machine-learning dependencies are the `ml` dependency group of the backend, so the scripts
in `ml/scripts/` can use the backend's code and the production image leaves them out. They run in the `ml` compose
service, which has the repo mounted at `/project` and works from `/project/ml`:

```bash
docker compose up -d --build ml
docker compose exec ml dvc repro
```

The profile keeps the service out of a plain `docker compose up --build`, so rebuild it by name after a dependency
change. For the IDE only, `uv sync --all-groups` in `backend/` installs every group into `backend/.venv`; the
pipeline itself expects the container. The service extends `backend-scripts`, so Django's settings work as expected,
with the log level at INFO to keep DVC's libraries quiet.

Keep the container running between sessions. `up -d` recreates it whenever the image or its compose config changed,
which kills whatever runs in it, so check that it is idle first. DVC remembers file hashes by inode, and a recreated
container may see new inodes and hash all of `data/testdata` again. Run DVC only in the container, never on the host as
well: the two see different paths and keep invalidating each other's hashes. On Windows it can help to move the project
to a WSL folder, and run it from there.

#### Access to the DVC remote

The DVC remote `storage` is `s3://uitslagenportaal-mlops/dvc` on Scaleway Object Storage (`nl-ams`), set in
`ml/.dvc/config`. You need a Scaleway API key with read and write access to objects in that bucket; it needs no
delete rights. Store it in `ml/.dvc/config.local`, which git ignores:

```bash
docker compose exec ml dvc remote modify --local storage access_key_id <access key>
docker compose exec ml dvc remote modify --local storage secret_access_key <secret key>
```

Where nothing should be written to disk, such as CI or a GPU VM, set `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`
instead; the `ml` service passes them through from the host. Check access with
`docker compose exec ml dvc status --cloud`.

#### Data

All data lives in `ml/data/` and is tracked with DVC; [ml/data/README.md](../ml/data/README.md) describes each
directory. `docker compose exec ml dvc pull` fetches it, about 9 GB for the test set alone.

#### Pipeline

`ml/dvc.yaml` defines the stages, each rerun only when its dependencies or params changed; paths are in `ml/data/`:

| Stage                     | Reads                                                                   | Writes                                 |
|---------------------------|-------------------------------------------------------------------------|----------------------------------------|
| `toc`                     | `testdata/`, the TOC code                                               | `tocs.json`                            |
| `orientations`            | `testdata/`, `tocs.json`                                                | `orientations.json`                    |
| `train_field_detector`    | `field-labels/`                                                         | `models/field-detector/`               |
| `extract_crops`           | `testdata/`, `tocs.json`, `orientations.json`, `models/field-detector/` | `crops/`                               |
| `split`                   | `crops/`                                                                | `split/`                               |
| `train_hf`                | `split/`, `crops/`                                                      | `models/<name>/`                       |
| `train_crnn_<variant>`    | `split/`, `crops/`                                                      | `models/crnn-<variant>/`               |
| `attention_maps`          | `models/crnn-attention/`, `split/validate.csv`                          | `evaluation/crnn-attention/attention/` |
| `evaluate_readers@<name>` | `split/test.csv`, `crops/`, the reader code                             | `evaluation/<name>/`                   |
| `evaluate_trained@<name>` | as `evaluate_readers`, and the model in `models/`                       | `evaluation/<name>/`                   |

`toc` is a full table-of-contents pass over the test set; it depends on `pv_toc.py` and `pv_classifier.py` in the
backend, so changing those reruns it. `orientations` stores the rotation of each page `extract_crops` reads, found
with Tesseract's orientation detection (`pv_ocr/utils/orientation.py`). That takes about a third of the time of
`extract_crops`, and doesn't depend on the detectors in `vote_tables.py`, so changing those reruns only
`extract_crops` and `split`. `extract_crops` places the areas with the field detector, which `train_field_detector`
trains on `field-labels/`. That is a fixed set tracked with `dvc add`, not a stage, so the detector is not trained on
its own output (see [field-labels](../ml/data/README.md#field-labels)). `ml/params.yaml` holds the params, such as
`jobs`, the number of worker processes; no stage depends on it, so changing it reruns nothing.

The stages after `split` read `crops/` but depend on `split/` alone. Each split CSV holds the md5 of every crop it
lists, so a change to the crop images reaches them through `split/`, and DVC checks the 283k crops only for `split`.

Any change in `testdata/` reruns `toc`, also a new or replaced 510b, which it doesn't read. Where no PV changed,
`dvc commit toc` records the new state without running it.

A full run takes hours.

`train_hf`, `train_crnn_flatten`, the `evaluate_readers` baselines and `evaluate_trained_retired` are frozen:
`crnn-attention` is the model worked on, and the others are kept as a reference. `repro` skips a frozen stage, and
`pull` still fetches its outputs. DVC cannot freeze one entry of a `foreach`, so a reader no longer evaluated moves to
`evaluate.retired`, with its entry in `dvc.lock` renamed to match, and back again to run it.

```bash
docker compose exec ml dvc repro                  # every stage that is out of date
docker compose exec ml dvc repro extract_crops    # up to this stage
docker compose exec ml dvc status                 # what would rerun, and why
docker compose exec ml python -m scripts.determine_tocs data/testdata/GR2026/0050-zeewolde /tmp/tocs.json
```

The last runs a script on its own, outside DVC, on part of the data: handy while developing it. Run the scripts as
modules with `-m`: `scripts/__init__.py` sets Django up before a script imports backend code, which a plain
`python scripts/….py` skips.

A `dvc` command that is killed, for instance by recreating the container, leaves its locks in `ml/.dvc/tmp`, and the
next one refuses to start. With no DVC process running in the container, delete `rwlock`, `rwlock.lock` and `lock`
there.

#### Evaluating number readers

A number reader reads the handwritten number in a crop: `NumberReader` in `backend/pv_ocr/readers/` takes a batch of
crops and returns, per crop, its digits and a confidence. `get_reader` picks one by name. The `evaluate_readers` stage
runs once per entry in `evaluate.readers` of `ml/params.yaml`, as `evaluate_readers@<name>`, so a reader whose code or
entry did not change is not run again. The stage is frozen, as its readers are the TrOCR baselines; remove `frozen` in
`ml/dvc.yaml` to evaluate a new reader. [ml/data/README.md](../ml/data/README.md#evaluation) describes the scores.

```bash
docker compose exec ml dvc repro evaluate_readers             # every reader
docker compose exec ml dvc repro evaluate_readers@trocr-small # one reader
docker compose exec ml dvc metrics show                       # the scores of every reader side by side
```

The runs are logged to the MLflow server of the `mlops` chart (see [deployments.md](deployments.md#mlops-chart)).
The `ml` service reaches it at `host.docker.internal:5005`, through a port-forward on the host; with Docker Engine
rather than Docker Desktop, the port-forward must also listen on the Docker bridge, `172.17.0.1` by default. Don't use
`0.0.0.0`: the server has no authentication. Set `MLFLOW_TRACKING_URI` to use another server.

```bash
kubectl -n mlops port-forward svc/mlflow 5005:80                                 # Docker Desktop
kubectl -n mlops port-forward --address 127.0.0.1,172.17.0.1 svc/mlflow 5005:80  # Docker Engine
```

The UI is at <http://localhost:5005>.

`CRNNReader` (`crnn`) reads a model of a `train_crnn_<variant>` stage. It is small enough to evaluate on a CPU, and reads its
confidence as the probability of its digits summed over every CTC alignment.

To add a reader, subclass `NumberReader`, register it in `READERS` in `pv_ocr/readers/__init__.py`, and add an entry
to `evaluate.readers` with `reader` set to its name and its options beside it. Its dependencies go in the `ml` group
and are imported in its own module, so the application does not load them. Hugging Face checkpoints are kept
in the `huggingface_cache` volume between containers.

#### Training a number reader

The `train_hf` stage fine-tunes the checkpoint in `train_hf` of `ml/params.yaml`, at its pinned `revision`, on the
`text` column of `split/train.csv`. After each epoch it reads a fixed sample of `validate-crops` crops of
`split/validate.csv` with digits alone allowed, as a `digits_only` reader does, keeps the epoch with the highest exact
match, and stops after `patience` epochs without a better one. It writes that model with its processor to
`data/models/<name>/`, which `TrOCRReader` loads as its `checkpoint`. The readers in `evaluate.trained` score such a
model; their stage, `evaluate_trained`, depends on the model folder, so a new model is evaluated again. Try a variant
with `dvc exp run -S train_hf.learning-rate=5e-5`.

The training run is logged to MLflow in the experiment `number-reader-training`, with the `train_hf` params as
`train.<name>`, the hash of `data/split`, the GPU and the instance type, and per epoch the loss and the validation exact
match. The model folder holds its run ID in `training_run.json`, and the evaluation run of a trained reader carries it
as the tag `training_run_id`, with the model's hash from `dvc.lock` as `model_md5`.

The model lives in the DVC output `data/models/<name>/`, pushed to the remote with the rest of the data; that is the
source of truth. MLflow holds the training and evaluation runs only, without a model registry.

The `train_crnn_<variant>` stages train a CRNN from scratch instead, one per entry in `train_crnn.variants`; each
takes the `train_crnn.defaults` it does not set. The variants differ in how the CNN's rows of
features are collapsed: `attention` weighs them per frame, so a frame can follow its digits rather than the row below,
and `flatten` projects them all. It trains mostly on augmented crops (`scripts/augment.py`): strokes of other crops
pasted at the edges, a moved crop box, on some slight rotation, shear and scaling, thicker, thinner or fainter ink, blur
and noise. Before those, an augmented crop can get a drawn grid of cell borders or have its writing stretched towards
the height of the box (`scripts/augment_borders.py`); both are off until `border-chance` or `stretch-chance` in
`train_crnn.defaults` is above 0. It keeps the epoch of the best exact match on the whole validate split, fits the
`temperature.json` of its confidence there, and resumes as `train_hf` does. The `attention_maps` stage renders where
`crnn-attention` looks in a sample of validate crops, read correctly and misread, and logs it to its training run. The
CRNN's training run logs under the names the Trainer of `train_hf` uses: every 100 steps `loss`, `grad_norm` and
`learning_rate`, per epoch `eval_loss` and `eval_exact_match`, the latter also per model, and at the end `train_loss`
and `best_exact_match`; it also logs `eval_macro_exact_match`, over the models with at least `evaluate.macro-min-crops`
crops as in the evaluation. `flatten` scored the same as `attention` on the test split, so `crnn-flatten` is retired and
`crnn-attention` kept, for its attention maps.

Training on the full train split needs a GPU; on a CPU it is far too slow.

##### Training on a Scaleway GPU instance

Train on a GPU instance created for the run and deleted afterwards: it is billed per hour, also when idle. Any GPU of
compute capability 7.5 or newer (Turing and later) works, but take one with bf16 tensor cores (Ampere or later),
since `train_hf.py` trains in bf16 whenever CUDA is available. Of Scaleway's types, the L4-1-24G is the cheapest that
fits; the L40S-1-48G is the fallback when L4 is out of stock, and an H100 is faster at a higher hourly price. Older
types such as the P100 do not work: CUDA 13 dropped them. The default `train_hf.batch-size` fits in 24 GB; on a
smaller GPU, lower it. The `ml` image holds PyPI's torch, built for CUDA 13, so the same locked dependencies run on a
laptop's CPU and on the GPU; the CUDA libraries make the image about 7.7 GB.

Steps 1, 2 and 7 use the [Scaleway CLI](https://github.com/scaleway/scaleway-cli) (`scw init` once); the rest runs
on any Ubuntu GPU instance that takes cloud-init user data, so another provider only needs its own create and delete
commands.

1. **Add your SSH key to the project**: Log in to Scaleway and go to Project Dashboard → SSH keys, and make sure your 
   key is added. These will get added to the instance automatically.
2. **Create the instance**, with a security group that allows only inbound TCP 22 for SSH access. Check the console for
   the zones that offer the type and have stock. The image *Ubuntu Noble GPU OS 13 (NVIDIA)* comes with the NVIDIA 
   driver and Docker set up for the GPU; 125 GB is the system volume Scaleway recommends for it. If an image from a 
   previous run is available it's a lot faster to use that one, it already contains most of the DVC data.
   Either use the following commands or create one through Scaleway's console.

   ```bash
   ZONE=fr-par-2 TYPE=L4-1-24G BRANCH=$(git branch --show-current)
   scw instance security-group create name=ssh-only inbound-default-action=drop zone=$ZONE   # once per zone
   scw instance security-group create-rule security-group-id=<id> protocol=TCP direction=inbound action=accept \
       dest-port-from=22 zone=$ZONE
   sed -e "s|@BRANCH@|$BRANCH|" -e "s|@INSTANCE_TYPE@|$TYPE|" ml/cloud-init.yaml > /tmp/cloud-init.yaml
   scw instance server create name=uitslagenportaal-ml-1 type=$TYPE zone=$ZONE image=ubuntu_noble_gpu_os_13_nvidia \
       root-volume=sbs:125GB ip=ipv4 security-group-id=<id> cloud-init=@/tmp/cloud-init.yaml
   ```

   [`ml/cloud-init.yaml`](../ml/cloud-init.yaml) installs `screen` and `kubectl`, clones the current branch, which must
   be pushed, to `/root/uitslagenportaal`, adds a `docker-compose.override.yml` that passes the GPU to `ml` and tags the
   training run with the instance type, and builds the `ml` image. Keep secrets out of it: the instance's metadata
   service serves it to any process on the instance.
3. **Wait for the setup and check the GPU.** `cloud-init status --wait` returns when the image is built; its output
   is in `/var/log/cloud-init-output.log`. `nvidia-smi` should list the GPU, with a CUDA version of 13.0 or later for
   the torch build.

   ```bash
   ssh root@<ip> 'cloud-init status --wait; nvidia-smi'
   ```

   If it reports an error, or `disabled` because the image ignored the user data, do on the instance by hand what
   [`ml/cloud-init.yaml`](../ml/cloud-init.yaml) does, skipping what already happened; `docker compose version`
   should work, or install the Compose plugin first. Note: copy the commands without leading spaces.

   ```bash
   apt-get update && apt-get install -y screen
   snap install kubectl --classic --channel=1.36/stable
   git clone --branch <branch> https://github.com/kiesraad/uitslagenportaal.git /root/uitslagenportaal
   cd /root/uitslagenportaal
   cat > docker-compose.override.yml <<'EOF'
   services:
     ml:
       environment:
         INSTANCE_TYPE: L4-1-24G  # the instance type, tagged on the training run
       deploy:
         resources:
           reservations:
             devices:
               - driver: nvidia
                 count: all
                 capabilities: [gpu]
   EOF
   docker compose build ml
   ```

4. **Set the DVC credentials** in the shell on the instance that step 5 starts `screen` from, as in
   [access to the DVC remote](#access-to-the-dvc-remote), so they are in no config file; the instance and its volumes
   are deleted afterwards. `read -rs` asks for the values and keeps them out of the shell history:

   ```bash
   read -rsp "Access key: " AWS_ACCESS_KEY_ID && echo && export AWS_ACCESS_KEY_ID
   read -rsp "Secret key: " AWS_SECRET_ACCESS_KEY && echo && export AWS_SECRET_ACCESS_KEY
   ```

5. **Reach MLflow.** The server has no authentication, so it is only ever forwarded to the Docker bridge of the
   instance, `172.17.0.1`, never to `0.0.0.0`. The instance forwards it itself, so your device needn't stay up during
   the run. It does so with the `mlflow-forwarder` service account of the `mlops` chart, which may port-forward in
   the `mlops` namespace and do nothing else. On your device, give the instance a kubeconfig with a token that expires
   after two days and cannot be revoked before that. The API server must accept connections from the instance's IP:

   ```bash
   SERVER=$(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}')
   CA=$(kubectl config view --minify --raw -o jsonpath='{.clusters[0].cluster.certificate-authority-data}')
   TOKEN=$(kubectl -n mlops create token mlflow-forwarder --duration=48h)
   cat <<EOF | ssh root@<ip> 'umask 077 && mkdir -p .kube && cat > .kube/config'
   apiVersion: v1
   kind: Config
   clusters: [{name: mlops, cluster: {server: $SERVER, certificate-authority-data: $CA}}]
   users: [{name: mlflow-forwarder, user: {token: $TOKEN}}]
   contexts: [{name: mlops, context: {cluster: mlops, user: mlflow-forwarder, namespace: mlops}}]
   current-context: mlops
   EOF
   ```
   
   Note: copy the commands without leading spaces. 
6. On the instance, keep the port-forward running in a `screen` window of its own; the loop restarts it when the
   connection drops:

   ```bash
   screen -dR mlflow
   while true; do kubectl port-forward --address 172.17.0.1 svc/mlflow 5005:80; sleep 5; done
   ```

   During training, the Trainer logs to MLflow in the background, and what it logs while MLflow is unreachable is
   lost. Once the model is saved, an unreachable MLflow no longer fails the `train_hf` stage, but the evaluation stages
   need it from the start.

7. **Run the pipeline** in `screen` on the instance, so it survives a dropped SSH session. `Ctrl+a`, `d` detaches;
   running `screen -dR train` again reattaches after logging in again.

   ```bash
   screen -dR train
   cd uitslagenportaal
   docker compose up -d ml
   docker compose exec ml python -c "import torch; print(torch.cuda.get_device_name())"
   docker compose exec ml dvc pull
   docker compose exec ml dvc repro
   docker compose exec ml dvc metrics show
   docker compose exec ml dvc push
   ```

   An interrupted `train_hf` or `train_crnn` resumes from its last epoch in `data/train-checkpoints/<name>/`, which a
   successful run deletes; delete it yourself to start over, for instance after changing `train_hf` or `train_crnn`
   params.

   To end `train_crnn` or `train_field_detector` early, put a `STOP` file in its checkpoint folder: the run stops
   after the current epoch and saves its best epoch so far, and `dvc repro` records it as a finished run.

   ```bash
   touch ml/data/train-checkpoints/field-detector/STOP   # on the instance, from the clone's root
   ```

8. **Bring the results back** to your clone: `dvc.lock`, `params.yaml` if an experiment changed it, and the
   `metrics.json` of each reader. New files only show in `git diff` once added with `--intent-to-add`. From the root
   of your clone:

   ```bash
   ssh root@<ip> 'cd uitslagenportaal && git add --intent-to-add ml/data/evaluation && git diff' | git apply
   ```

9. **Delete the instance** with its volumes and IP, and check that nothing is left:

   ```bash
   scw instance server delete <server-id> with-volumes=all with-ip=true force-shutdown=true zone=$ZONE
   scw instance server list zone=$ZONE; scw block volume list zone=$ZONE
   ```
   Optionally create an image before deletion, so it's easy to create a new instance with the data already checked out.
