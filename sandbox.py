"""Session-only sample register. Never copy live payment records into a demo."""
from tempfile import TemporaryDirectory
from desk import Desk,write_record
def workspace(session,live):
    if 'desk' not in session:
        folder=TemporaryDirectory()
        d=Desk(folder.name)
        d.info='Practice workspace'
        d.sync='Private practice · Sheets off'
        with d.db() as db:
            write_record(db,'master',[dict(builder='Halcyra',bank_names=['Bluequarry Infratech LLP'])])
        session.update(folder=folder,desk=d)
    return session['desk']
